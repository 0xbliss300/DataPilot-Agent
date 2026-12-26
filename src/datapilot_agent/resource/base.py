"""按能力分离协议，保留旧查询异常的导入路径。"""
from typing import Protocol, runtime_checkable
from .types import QueryResult, ResourceInfo
from .errors import QueryDenied, QueryError, QueryTimeout


@runtime_checkable
class Resource(Protocol):
    @property
    def info(self) -> ResourceInfo: ...


@runtime_checkable
class SQLResource(Resource, Protocol):
    def execute(self, sql: str, *, timeout_seconds: float, max_rows: int) -> QueryResult:
        """执行只读查询。实现必须落实调用方传入的秒数和行数上限。"""
        ...
