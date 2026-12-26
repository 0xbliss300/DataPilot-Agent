"""不可变的动作参数，避免把会话、编排器或执行资源作为业务输入。"""
from dataclasses import dataclass
from datetime import date
from typing import Literal, Mapping

from .results import QueryResult
from ..llm.contracts import GenerateSQLRequest
from ..memory.session_memory import MonthTopic
from ..memory.types import BusinessState, PendingClarification


@dataclass(frozen=True)
class SQLInput:
    sql: str
    candidate_id: str
    purpose: Literal["candidate", "reference"] = "candidate"

    def __post_init__(self):
        if self.purpose not in ("candidate", "reference"):
            raise ValueError("未知 SQL 用途")


@dataclass(frozen=True)
class VerifyInput:
    request: GenerateSQLRequest
    sql: str
    result: QueryResult
    candidate_id: str
    item_id: str | int | None


@dataclass(frozen=True)
class ClarifyInput:
    question: str
    pending_comparison: bool = False
    confirmed_topic: MonthTopic | None = None
    confirmed: BusinessState | None = None
    pending: PendingClarification | None = None
    turn: int = 0
    reference_date: date | None = None
    timezone: str = "Asia/Shanghai"
    allowed_columns: Mapping[str, tuple[str, ...]] | None = None
    permission_version: str = "orders-refunds-v1"


@dataclass(frozen=True)
class MonthlyInput:
    target: str
    baseline: str
    unit: str
    candidate: QueryResult | None
    reference: QueryResult
    metric: str = "净销售额"
    display_unit: str = ""
    include_rate: bool = False


@dataclass(frozen=True)
class RenderInput:
    result: QueryResult
    unit: str | None = None
    labels: tuple[str, ...] | None = None
    summary: str = ""
    warnings: tuple[str, ...] = ()
    metric: str = ""
    display_unit: str = ""
    dimensions: tuple[str, ...] = ()
