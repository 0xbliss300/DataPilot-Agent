"""会话业务快照的读写接口。澄清只依赖读取协议。"""
from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Protocol

from .types import BusinessState, PendingClarification


MONTH = re.compile(r"(?<!\d)(\d{4})\s*年\s*(0?[1-9]|1[0-2])\s*月")


@dataclass(frozen=True)
class MonthTopic:
    year: str
    template: str
    permission_version: str = "orders-refunds-v1"

    def resolve(self, month):
        """只替换明确的年月，保留原问题的指标、单位和附加条件。"""
        return MONTH.sub(f"{self.year}年{month}月", self.template, count=1)


@dataclass(frozen=True)
class BusinessSnapshot:
    confirmation: BusinessState | MonthTopic | None = None
    pending: PendingClarification | None = None

    @property
    def confirmed(self) -> BusinessState | None:
        return self.confirmation if isinstance(self.confirmation, BusinessState) else None

    @property
    def topic(self) -> MonthTopic | None:
        return self.confirmation if isinstance(self.confirmation, MonthTopic) else None


class BusinessReader(Protocol):
    def snapshot(self, conv_id: str) -> BusinessSnapshot: ...

    def get_confirmed(self, conv_id: str) -> BusinessState | None: ...

    def get_pending(self, conv_id: str) -> PendingClarification | None: ...


class BusinessStore(BusinessReader, Protocol):
    @property
    def has_pending(self) -> bool: ...

    @property
    def topics(self) -> Mapping[str, MonthTopic]: ...

    def commit(self, conv_id: str, state: BusinessState | MonthTopic | None) -> None: ...

    def save_pending(self, conv_id: str, pending: PendingClarification) -> None: ...

    def cancel_pending(self, conv_id: str) -> None: ...

    def clear(self, conv_id: str | None = None) -> None: ...
