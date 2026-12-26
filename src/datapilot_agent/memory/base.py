"""按会话划分读写接口，澄清只需获得业务快照。"""
from typing import Protocol

from .types import BusinessState, PendingClarification


class BusinessReader(Protocol):
    def get_confirmed(self, conv_id: str) -> BusinessState | None: ...

    def get_pending(self, conv_id: str) -> PendingClarification | None: ...


class BusinessStore(BusinessReader, Protocol):
    def commit(self, conv_id: str, state: BusinessState) -> None: ...

    def save_pending(self, conv_id: str, pending: PendingClarification) -> None: ...

    def cancel_pending(self, conv_id: str) -> None: ...

    def clear(self, conv_id: str | None = None) -> None: ...
