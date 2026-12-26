"""用户可见的完整问答轮次，按会话隔离。"""
from collections import defaultdict, deque
from dataclasses import dataclass

from ..core.message import AgentMessage


@dataclass(frozen=True)
class ConversationTurn:
    number: int
    question: str
    reply: str
    status: str
    local: bool
    request_id: str


PUBLIC_STATUSES = {"SUCCESS", "CLARIFY", "MISSING_TOPIC", "UNSUPPORTED", "CANCELLED"}


class ConversationMemory:
    """只记录根请求的完整结果。保留最近二十轮，主模型最多读取六轮。"""

    def __init__(self):
        self._turns = defaultdict(lambda: deque(maxlen=20))

    def next_turn(self, conv_id):
        """返回下一轮来源编号，历史截断后仍单调递增。"""
        turns = self._turns.get(conv_id)
        return turns[-1].number + 1 if turns else 1

    def append(self, conv_id, question, reply, status, *, local=False, request_id=""):
        """追加已完成轮次。拒绝、超时及失败详情不进入后续提示。"""
        if status not in PUBLIC_STATUSES:
            reply = "本次请求未完成。"
        self._turns[conv_id].append(
            ConversationTurn(self.next_turn(conv_id), question, reply, status, local, request_id)
        )

    def recent_turns(self, conv_id):
        """按发生顺序返回当前会话保留的完整轮次快照。"""
        return tuple(self._turns.get(conv_id, ()))

    def messages(self, conv_id):
        """构造独立的主模型消息副本，本地 SQL 问答仅通过业务状态衔接。"""
        return [dict(role=role, content=text)
                for turn in self.recent_turns(conv_id)[-6:] if not turn.local and turn.status in PUBLIC_STATUSES
                for role, text in (("user", turn.question), ("assistant", turn.reply))]

    @property
    def history(self):
        """兼容原 AgentMessage 列表读取，修改副本不会污染会话。"""
        return defaultdict(list, {
            conv: [message for turn in turns for message in (
                AgentMessage("user", turn.question), AgentMessage("analyst", turn.reply))]
            for conv, turns in self._turns.items()
        })

    def clear(self, conv_id=None):
        """清空指定会话，不传编号则清空所有轮次。"""
        if conv_id is None:
            self._turns.clear()
        else:
            self._turns.pop(conv_id, None)
