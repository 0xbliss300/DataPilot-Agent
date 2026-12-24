from contextlib import nullcontext
import inspect

from .base import ActionOutput, QueryResult
from ..resource.base import QueryDenied, QueryError, Resource


def _accepts_timeout_seconds(fn) -> bool:
    try:
        param = inspect.signature(fn).parameters.get("timeout_seconds")
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


class SQLAction:
    def __init__(self, resource: Resource, memory, observer=None, turn_cache=None):
        self.turn_cache = turn_cache
        self.observer = observer
        self.resource = resource
        self.memory = memory

    def run(self, context, sql, *, state=None, span=None, clock=None) -> ActionOutput[QueryResult]:
        """同步请求内去重。缓存失败结果以防重复生成同一错误时再次查库。"""
        sql = sql.strip()
        key = (context.conv_id, context.request_id, context.snapshot_id, context.permission_version, sql)
        cache = self.memory.results
        # 同一外层请求的多次工具调用共享缓存，跨轮由调用方新建。
        if self.turn_cache is not None:
            cache = self.turn_cache
            key = (context.conv_id, context.snapshot_id, context.permission_version, sql)
        hit = key in cache
        stage = "sql.cache" if hit else "sql.execute"
        cm = span(stage, agent="SQLAction") if span else nullcontext({})
        with cm as event:
            event["cache_hit"] = hit
            if hit:
                if state:
                    state.cache_hits += 1
            else:
                # 实际访问资源前取阶段上限与总剩余时间的较小值，超时立即中断。
                now = None if clock is None else clock()
                timeout = context.stage_timeout(context.sql_timeout, now=now) if hasattr(context, "stage_timeout") else None
                if state:
                    state.sql_executions += 1
                cache[key] = self._execute(sql, timeout_seconds=timeout)
            result = cache[key]
            # 仅向当前请求的页面返回已有结果，不写入追踪日志，也不再次执行。
            if self.observer:
                self.observer(sql, result, hit)
            event.update(status=result.status, error_code=result.error_code)
            return result

    def _execute(self, sql, *, timeout_seconds=None):
        try:
            if timeout_seconds is not None and _accepts_timeout_seconds(self.resource.execute):
                data = self.resource.execute(sql, timeout_seconds=timeout_seconds)
            else:
                data = self.resource.execute(sql)
            return ActionOutput("success", data)
        except QueryDenied as exc:
            return ActionOutput("denied", error_code="DENIED", message=str(exc))
        except QueryError as exc:
            # SQLite 原始异常可能夹带 SQL 片段，反馈只发送固定分类。
            missing = str(exc).startswith("no such column:")
            return ActionOutput("failed", retryable=True,
                                error_code="UNKNOWN_COLUMN" if missing else "SQL_ERROR",
                                message="请核对授权字段名" if missing else "请检查 SQLite 语法与聚合方式")
        except ValueError as exc:
            return ActionOutput("failed", error_code="QUERY_LIMIT", message=str(exc))
