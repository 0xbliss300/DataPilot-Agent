from typing import Protocol
from ..action.base import QueryResult


class Resource(Protocol):
    def execute(self, sql: str) -> QueryResult: ...


class QueryTimeout(TimeoutError, ValueError):
    """SQLite 超时，兼容旧调用方按 ValueError 捕获查询限制。"""


class QueryError(ValueError):
    """允许模型修订的 SQL 错误。"""


class QueryDenied(ValueError):
    """权限或语句类型违规，直接终止。"""
