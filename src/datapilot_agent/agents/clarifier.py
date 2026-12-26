"""读取本会话的不可变业务快照，状态写入由根请求编排层负责。"""
from ..action.payloads import ClarifyInput
from ..core.sql_precheck import is_denied_question


class ClarifierAgent:
    denied = staticmethod(is_denied_question)

    @staticmethod
    def resolve(execute, action, memory, conv_id, question, *, turn=0, reference_date=None,
                timezone="Asia/Shanghai", allowed_columns=None, permission_version="orders-refunds-v1"):
        """按会话读取条件，交给澄清动作复核本轮权限并返回候选决策。"""
        return execute(action, ClarifyInput(
            question, confirmed_topic=memory.topics.get(conv_id),
            confirmed=memory.business.get_confirmed(conv_id), pending=memory.business.get_pending(conv_id),
            turn=turn, reference_date=reference_date, timezone=timezone,
            allowed_columns=allowed_columns, permission_version=permission_version,
        ))
