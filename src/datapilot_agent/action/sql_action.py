from contextlib import nullcontext

from .base import ActionOutput, QueryResult
from ..resource.base import QueryDenied, QueryError, Resource


class SQLAction:
    def __init__(self, resource: Resource, memory):
        self.resource = resource
        self.memory = memory

    def run(self, context, sql, *, state=None, span=None) -> ActionOutput[QueryResult]:
        """同步请求内去重。缓存失败结果以防重复生成同一错误时再次查库。"""
        sql = sql.strip()
        key = (context.conv_id, context.request_id, context.snapshot_id, context.permission_version, sql)
        hit = key in self.memory.results
        with (span("sql.cache" if hit else "sql.execute") if span else nullcontext({})) as event:
            event["cache_hit"] = hit
            if hit:
                if state:
                    state.cache_hits += 1
            else:
                if state:
                    state.sql_executions += 1
                self.memory.results[key] = self._execute(sql)
            result = self.memory.results[key]
            event.update(status=result.status, error_code=result.error_code)
            return result

    def _execute(self, sql):
        try:
            return ActionOutput("success", self.resource.execute(sql))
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
