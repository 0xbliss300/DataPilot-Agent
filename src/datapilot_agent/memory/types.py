"""不可变业务快照，日期采用左闭右开区间，不保存查询结果或自由文本。"""
from dataclasses import dataclass
from datetime import date
from typing import Literal


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date

    def __post_init__(self):
        if self.start >= self.end:
            raise ValueError("日期区间必须非空")

    @property
    def month(self) -> str:
        """供按月查询使用的年月。"""
        return self.start.isoformat()[:7]


@dataclass(frozen=True)
class FieldSource:
    """turn 保留值的产生轮次，继承后 original_kind 仍可区分指定和推导。"""
    field: str
    kind: Literal["explicit", "inherited", "derived", "default", "schema"]
    turn: int
    original_kind: str = ""


@dataclass(frozen=True)
class BusinessState:
    metric: str = ""
    target: DateRange | None = None
    baseline: DateRange | None = None
    comparison: str = ""
    unit: str = ""  # 比较的呈现方式，独立于金额的存储和显示单位。
    dimensions: tuple[str, ...] = ()
    refund_basis: str = ""
    sources: tuple[FieldSource, ...] = ()
    storage_unit: str = ""
    display_unit: str = ""
    permission_version: str = ""
    # 尚未补齐的年月独立保存，禁止以当前年份填充裸月份。
    year: int | None = None
    month: int | None = None
    baseline_month: int | None = None
    commerce_group: str = ""
    top: int = 0
    # 仅保存最近一次已展示的实体，不缓存整张结果或旧 SQL。
    ranking: tuple[tuple[int, str], ...] = ()
    category_id: int | None = None
    category_name: str = ""
    product_ids: tuple[int, ...] = ()
    region: str = ""
    ordering: str = "desc"
    snapshot_id: str = ""
    # 分批只用于规划子请求。零表示请求全量。
    batch_size: int = 0
    batch_offset: int = 0

    def __post_init__(self):
        object.__setattr__(self, "dimensions", tuple(self.dimensions))
        object.__setattr__(self, "sources", tuple(self.sources))

    def source(self, field: str) -> FieldSource | None:
        """返回本字段最近的取值依据，未赋值时返回 None。"""
        return next((s for s in self.sources if s.field == field), None)

    @property
    def is_followup(self) -> bool:
        return any(s.kind == "inherited" for s in self.sources)

    @property
    def refund_attribution(self) -> str:
        return self.refund_basis


@dataclass(frozen=True)
class PendingClarification:
    state: BusinessState
    missing_fields: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self, "missing_fields", tuple(self.missing_fields))
