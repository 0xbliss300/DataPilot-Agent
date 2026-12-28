from contextlib import nullcontext
from copy import copy

from .base import ActionOutput
from .payloads import SQLInput
from .results import QueryResult
from ..core.context import AgentContext
from ..core.middleware import stage_budget
from ..memory.execution_memory import ExecutionMemory
from ..resource.base import QueryDenied, QueryError, SQLResource
from ..resource.stats import BUSINESS_DB, operation


class SQLAction:
    name = "sql"

    def __init__(self, resource: SQLResource, memory, observer=None, turn_cache=None):
        self.execution = memory.execution if turn_cache is None else ExecutionMemory(turn_cache)
        self.observer = observer
        self.resource = resource
        self.memory = memory

        self.state = self.span = self.clock = None
        self.resource_policy = None

    def bind(self, *, state, span=None, clock=None, resource_policy=None):
        """为当前请求绑定预算计时和追踪，保留原执行器与缓存。"""
        bound = copy(self)
        bound.state, bound.span, bound.clock = state, span, clock
        bound.resource_policy = resource_policy
        return bound

    def validate(self, context, payload, schema):
        """只对生成的候选启用。返回可修订失败或 None，权限拒绝由上层统一记录。"""
        from ..core.sql_feedback import repair_hint
        from ..core.sql_validation import diagnose

        with self.span("sql.validate", agent="SQLAction", validation_stage="precheck") as event:
            context.budget.check(self.clock())
            failure = diagnose(payload.sql, schema, self.resource_policy)
            context.budget.check(self.clock())
            if failure:
                code, function = failure
                event.update(status="failed", error_code=code)
                return ActionOutput.failure(code, repair_hint(code, schema, function), retryable=True)
        return None

    def run(self, context: AgentContext, payload: SQLInput) -> ActionOutput[QueryResult]:
        """同步请求内去重。缓存失败结果以防重复生成同一错误时再次查库。"""
        state, span, clock = self.state, self.span, self.clock
        sql = payload.sql.strip()
        # 同轮工具调用按根请求共享。不同授权、快照或行数上限禁止复用结果。
        max_rows = min(context.max_rows, getattr(self.resource, "max_rows", context.max_rows))
        if self.resource_policy is not None:
            max_rows = min(max_rows, self.resource_policy.max_rows)
        key = self.execution.key(context, self.resource, max_rows, sql)
        result = self.execution.lookup(key)
        hit = result is not None
        stage = "sql.cache" if hit else "sql.execute"
        cm = span(stage, agent="SQLAction", executed=False) if span else nullcontext({})
        with cm as event:
            context.budget.check(clock() if clock else None)
            event.update(cache_hit=hit, sql_purpose=payload.purpose)
            if not hit:
                event["validation_stage"] = "execute"
            if hit:
                if state:
                    state.cache_hits += 1
                with operation(state, BUSINESS_DB, event, hit=True):
                    event["executed"] = True
            else:
                # 实际访问资源前取阶段上限与总剩余时间的较小值，超时立即中断。
                cap = min(context.sql_timeout, getattr(self.resource, "timeout_seconds", context.sql_timeout))
                if self.resource_policy is not None:
                    cap = min(cap, self.resource_policy.timeout_seconds)
                with self.execution.run_candidate(key, context, payload), stage_budget(context, cap, clock) as timeout:
                    event.update(stage_timeout=timeout, stage_timeout_ms=round(timeout * 1000, 3), executed=True)
                    if state:
                        state.sql_executions += 1
                    result = self._execute(sql, event, timeout_seconds=timeout, max_rows=max_rows)
                # 超时或超过本次限制的原始结果不能进入共享缓存。
                self.execution.store(key, result)
            self.execution.record(context, payload, result.status.value, error_code=result.error_code,
                                  cache_hit=hit, cache_key=key)
            # 仅向当前请求的页面返回已有结果，不写入追踪日志，也不再次执行。
            if self.observer:
                self.observer(sql, result, hit)
                context.budget.check(clock() if clock else None)
            event.update(status=result.status.value, error_code=result.error_code)
            return result

    def _execute(self, sql, event, *, timeout_seconds, max_rows):
        try:
            with operation(self.state, BUSINESS_DB, event):
                data = self.resource.execute(sql, timeout_seconds=timeout_seconds, max_rows=max_rows)
                if type(data) is not QueryResult:
                    raise TypeError("SQL 资源必须返回 QueryResult")
                if len(data.rows) > max_rows:
                    raise ValueError(f"结果超过 {max_rows} 行，请缩小查询范围")
                event["row_count"] = len(data.rows)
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
