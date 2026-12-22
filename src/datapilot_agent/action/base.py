from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ActionOutput:
    columns: tuple
    rows: tuple


class Action(Protocol):
    def run(self, context, sql: str) -> ActionOutput: ...
