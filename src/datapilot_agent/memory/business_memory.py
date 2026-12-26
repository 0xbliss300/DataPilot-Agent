"""每个会话仅保留最新确认条件和一份待补充条件。"""
from .types import BusinessState, PendingClarification


class BusinessMemory:
    def __init__(self):
        self._confirmed: dict[str, BusinessState] = {}
        self._pending: dict[str, PendingClarification] = {}

    @property
    def has_pending(self) -> bool:
        """仅供旧接口查看当前实例是否有未完澄清。"""
        return bool(self._pending)

    def get_confirmed(self, conv_id: str) -> BusinessState | None:
        """返回本会话最近成功确认的业务条件。"""
        return self._confirmed.get(conv_id)

    def get_pending(self, conv_id: str) -> PendingClarification | None:
        """返回本会话尚未补齐的条件。"""
        return self._pending.get(conv_id)

    def commit(self, conv_id: str, state: BusinessState) -> None:
        """由编排层在成功后提交快照并结束本轮澄清。"""
        self._confirmed[conv_id] = state
        self.cancel_pending(conv_id)

    def save_pending(self, conv_id: str, pending: PendingClarification) -> None:
        """覆盖待确认条件，保留最近一次成功主题。"""
        self._pending[conv_id] = pending

    def cancel_pending(self, conv_id: str) -> None:
        """取消未完成的提问，重复调用安全。"""
        self._pending.pop(conv_id, None)

    def clear(self, conv_id: str | None = None) -> None:
        """清理指定会话，省略会话时清理当前实例全部条件。"""
        if conv_id is None:
            self._confirmed.clear()
            self._pending.clear()
        else:
            self._confirmed.pop(conv_id, None)
            self.cancel_pending(conv_id)
