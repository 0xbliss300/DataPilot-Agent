from typing import Protocol
from ..action.base import QueryResult


class Resource(Protocol):
    def execute(self, sql: str) -> QueryResult: ...


class QueryError(ValueError):
    """允许模型修订的 SQL 错误。"""


class QueryDenied(ValueError):
    """权限或语句类型违规，直接终止。"""
