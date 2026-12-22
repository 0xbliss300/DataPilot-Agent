from dataclasses import dataclass
from typing import Generic, Literal, Protocol, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class QueryResult:
    """只读查询的数据和耗时。空行集与包含 NULL 的行不同。"""
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    elapsed_ms: float


@dataclass(frozen=True)
class ActionOutput(Generic[T]):
    status: Literal["success", "failed", "denied", "need_clarification"]
    data: T | None = None
    error_code: str | None = None
    message: str = ""
    retryable: bool = False


class Action(Protocol):
    def run(self, context, sql: str) -> ActionOutput[QueryResult]: ...
