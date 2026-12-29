"""每个会话仅保留最新确认条件和一份待补充条件。"""
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from .base import BusinessReader, BusinessSnapshot, MonthTopic
from .types import BusinessState, PendingClarification


_EMPTY = BusinessSnapshot()


class BusinessView:
    """提供澄清和兼容调用方需要的只读视图。"""

    def __init__(self, reader: BusinessReader):
        self._reader = reader

    def snapshot(self, conv_id: str) -> BusinessSnapshot:
        return self._reader.snapshot(conv_id)

    def get_confirmed(self, conv_id: str) -> BusinessState | None:
        return self.snapshot(conv_id).confirmed

    def get_pending(self, conv_id: str) -> PendingClarification | None:
        return self.snapshot(conv_id).pending


class BusinessMemory:
    def __init__(self):
        self._sessions: dict[str, BusinessSnapshot] = {}

    @property
    def has_pending(self) -> bool:
        """仅供旧接口查看当前实例是否有未完澄清。"""
        return any(snapshot.pending is not None for snapshot in self._sessions.values())

    @property
    def topics(self) -> Mapping[str, MonthTopic]:
        """从已确认状态导出旧月度模板的只读映射。"""
        return MappingProxyType({
            conv_id: snapshot.topic
            for conv_id, snapshot in self._sessions.items()
            if snapshot.topic is not None
        })

    def snapshot(self, conv_id: str) -> BusinessSnapshot:
        """一次读取本会话的确认状态和待补充条件。"""
        return self._sessions.get(conv_id, _EMPTY)

    def get_confirmed(self, conv_id: str) -> BusinessState | None:
        """返回本会话最近成功确认的结构化业务条件。"""
        return self.snapshot(conv_id).confirmed

    def get_pending(self, conv_id: str) -> PendingClarification | None:
        """返回本会话尚未补齐的条件。"""
        return self.snapshot(conv_id).pending

    def commit(self, conv_id: str, state: BusinessState | MonthTopic | None) -> None:
        """成功后替换整份快照，结束本轮澄清。"""
        if state is None:
            self._sessions.pop(conv_id, None)
        else:
            self._sessions[conv_id] = BusinessSnapshot(confirmation=state)

    def save_pending(self, conv_id: str, pending: PendingClarification) -> None:
        """覆盖待确认条件，保留最近一次成功主题。"""
        self._sessions[conv_id] = replace(self.snapshot(conv_id), pending=pending)

    def cancel_pending(self, conv_id: str) -> None:
        """取消未完成的提问，重复调用安全。"""
        self.commit(conv_id, self.snapshot(conv_id).confirmation)

    def clear(self, conv_id: str | None = None) -> None:
        """清理指定会话，省略会话时清理当前实例全部条件。"""
        if conv_id is None:
            self._sessions.clear()
        else:
            self._sessions.pop(conv_id, None)


def with_ranking(state, table):
    """只保留表格展示顺序下的真实编号与名称。空集、名单和非排名结果清除引用。"""
    ranked = state.commerce_group in ("product", "category") and state.metric != "unsold"
    refs = tuple((r[0], r[1]) for r in table.rows if type(r[0]) is int) if ranked else ()
    if state.comparison=="select_current":
        return replace(state,ranking=refs,product_ids=tuple(k for k,_ in refs),comparison="fixed")
    return replace(state, ranking=refs)
