from contextlib import nullcontext
from copy import copy
import inspect

from .base import ActionOutput
from .payloads import SQLInput
from .results import QueryResult
from ..core.context import AgentContext
from ..core.middleware import stage_budget
from ..resource.base import QueryDenied, QueryError, Resource


def _accepts_keyword(fn, name) -> bool:
    try:
        param = inspect.signature(fn).parameters.get(name)
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


class SQLAction:
    name = "sql"

    def __init__(self, resource: Resource, memory, observer=None, turn_cache=None):
        self.turn_cache = turn_cache
        self.observer = observer
        self.resource = resource
        self.memory = memory

        self.state = self.span = self.clock = None

    def bind(self, *, state, span=None, clock=None):
        """为当前请求绑定预算计时和追踪，保留原执行器与缓存。"""
        bound = copy(self)
        bound.state, bound.span, bound.clock = state, span, clock
        return bound

    def run(self, context: AgentContext, payload: SQLInput) -> ActionOutput[QueryResult]:
        """同步请求内去重。缓存失败结果以防重复生成同一错误时再次查库。"""
        state, span, clock = self.state, self.span, self.clock
        sql = payload.sql.strip()
        # 同轮工具调用按根请求共享。不同授权、快照或行数上限禁止复用结果。
        shared = self.turn_cache is not None
        cache = self.turn_cache if shared else self.memory.results
        request_id = context.root_request_id if shared else context.request_id
        max_rows = min(context.max_rows, getattr(self.resource, "max_rows", context.max_rows))
        key = (context.conv_id, request_id, context.snapshot_id, context.permission_version, max_rows, sql)
        hit = key in cache
        stage = "sql.cache" if hit else "sql.execute"
        cm = span(stage, agent="SQLAction", executed=False) if span else nullcontext({})
        with cm as event:
            context.budget.check(clock() if clock else None)
            event.update(cache_hit=hit, sql_purpose=payload.purpose)
            if hit:
                if state:
                    state.cache_hits += 1
                event["executed"] = True
            else:
                # 实际访问资源前取阶段上限与总剩余时间的较小值，超时立即中断。
                cap = min(context.sql_timeout, getattr(self.resource, "timeout_seconds", context.sql_timeout))
                with stage_budget(context, cap, clock) as timeout:
                    event.update(stage_timeout=timeout, stage_timeout_ms=round(timeout * 1000, 3), executed=True)
                    if state:
                        state.sql_executions += 1
                    result = self._execute(sql, timeout_seconds=timeout, max_rows=max_rows)
                # 超时或超过本次限制的原始结果不能进入共享缓存。
                cache[key] = result
            result = cache[key]
            # 仅向当前请求的页面返回已有结果，不写入追踪日志，也不再次执行。
            if self.observer:
                self.observer(sql, result, hit)
                context.budget.check(clock() if clock else None)
            event.update(status=result.status.value, error_code=result.error_code)
            return result

    def _execute(self, sql, *, timeout_seconds, max_rows):
        try:
            limits = dict(timeout_seconds=timeout_seconds, max_rows=max_rows)
            kwargs = {k: v for k, v in limits.items() if _accepts_keyword(self.resource.execute, k)}
            data = self.resource.execute(sql, **kwargs)
            if len(data.rows) > max_rows:
                raise ValueError(f"结果超过 {max_rows} 行，请缩小查询范围")
            return ActionOutput.success(data)
        except TimeoutError:
            raise
        except QueryDenied as exc:
            return ActionOutput.denied(str(exc))
        except QueryError as exc:
            # SQLite 原始异常可能夹带 SQL 片段，反馈只发送固定分类。
            missing = str(exc).startswith("no such column:")
            return ActionOutput.failure(
                "UNKNOWN_COLUMN" if missing else "SQL_ERROR",
                "请核对授权字段名" if missing else "请检查 SQLite 语法与聚合方式", retryable=True,
            )
        except ValueError as exc:
            return ActionOutput.failure("QUERY_LIMIT", str(exc))
