"""动作返回的业务数据，状态和错误由 ActionOutput 承载。"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, get_args

from ..core.errors import STOP_REASONS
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


@dataclass(frozen=True)
class SalesQueryResult:
    """单次销售查询结果。保留原始值，只有展示和模型观察时才转换为文本。"""
    question: str
    reply: str
    reason: str
    table: QueryResult | None = None
    attempts: tuple[dict, ...] = ()
    source: str = ""
    calls: int = 0
    executions: int = 0
    probe_calls: int = 0
    cache_hits: int = 0
    elapsed: float = 0
    verified: bool = False
    display_state: BusinessState | None = None
    display_values: tuple = ()
    dataset: str = ""
    verified_product: bool = False
    steps: tuple["SalesQueryResult", ...] = ()
    step_id: int = 0
    depends_on: tuple[int, ...] = ()
    expected_output: str = ""

    def __post_init__(self):
        if type(self.reason) is not str or self.reason not in STOP_REASONS | {"FAILED"}:
            raise ValueError("销售查询返回了无效的结束原因")
        if type(self.reply) is not str or type(self.question) is not str:
            raise TypeError("销售查询需要文本问题和回复")
        if self.table is not None and type(self.table) is not QueryResult:
            raise TypeError("销售查询表格类型错误")
        if any(type(n) is not int or n < 0 for n in
               (self.calls, self.executions, self.probe_calls, self.cache_hits)):
            raise ValueError("调用次数必须为非负整数")

    def text_rows(self):
        return [[None if v is None else str(v) for v in row] for row in self.table.rows] if self.table else []

    def __getitem__(self, key):
        # 兼容直接读取工具执行明细和计数的旧调用方。
        if key not in self.__dataclass_fields__:
            raise KeyError(key)
        return getattr(self, key)
