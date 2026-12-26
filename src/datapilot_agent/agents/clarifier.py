"""将本会话的必要状态交给澄清动作，保留主模型委派前的权限预检。"""
from ..action.payloads import ClarifyInput
from ..core.sql_precheck import is_denied_question


class ClarifierAgent:
    denied = staticmethod(is_denied_question)

    @staticmethod
    def resolve(execute, action, memory, conv_id, question):
        """读取已确认主题，仅按本次决策更新待补充标志。"""
        payload = ClarifyInput(question, memory.pending_comparison, memory.topics.get(conv_id))
        output = execute(action, payload)
        memory.pending_comparison = bool(output.data and output.data.pending_comparison)
        return output
