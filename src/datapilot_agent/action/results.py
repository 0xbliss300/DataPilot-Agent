"""动作返回的业务数据，状态和错误由 ActionOutput 承载。"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, get_args

from ..memory.types import BusinessState, PendingClarification
from ..verification.risk import Risk
from ..resource.types import QueryResult

ReviewVerdict = Literal["pass", "revise", "skipped", "not_applicable", "error"]


@dataclass(frozen=True)
class ReviewDecision:
    """探针的业务结论，独立于探针是否执行成功。"""
    verdict: ReviewVerdict
    risk: Risk
    code: str = ""
    hint: str = ""

    def __post_init__(self):
        if self.verdict not in get_args(ReviewVerdict):
            raise ValueError("未知复查结论")


@dataclass(frozen=True)
class ClarifyResult:
    """返回确认的年月和单位，由编排层更新会话状态。"""
    target: str = ""
    baseline: str = ""
    unit: str = ""
    pending_comparison: bool = False
    intent: str = "query"
    missing_fields: tuple[str, ...] = ()
    resolved_question: str = ""
    state: BusinessState | None = None
    pending: PendingClarification | None = None
    cancel_pending: bool = False


ClarificationDecision = ClarifyResult


@dataclass(frozen=True)
class RenderResult:
    """可直接展示给用户的内容。"""
    content: str


@dataclass(frozen=True)
class MonthlyResult:
    """金额差以分计，订单数差以笔计，变化率为未乘 100 的比值。缺月或基准非正时不推算变化率。"""
    result: QueryResult
    source: str
    summary: str
    delta_cents: int | None = None
    change_rate: Decimal | None = None
    delta_count: int | None = None
