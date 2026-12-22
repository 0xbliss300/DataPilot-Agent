from typing import Protocol
from ..action.base import ActionOutput


class Resource(Protocol):
    def execute(self, sql: str) -> ActionOutput: ...


class QueryError(ValueError):
    """A malformed query the model can correct."""
