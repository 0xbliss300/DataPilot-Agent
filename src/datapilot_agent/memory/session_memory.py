"""聚合三类记忆，保留单月模板和旧版读取接口。"""
from dataclasses import dataclass
import re

from .business_memory import BusinessMemory
from .conversation_memory import ConversationMemory
from .execution_memory import ExecutionMemory


@dataclass(frozen=True)
class MonthTopic:
    year: str
    template: str

    def resolve(self, month):
        """只替换明确的年月，保留原问题的指标、单位和附加条件。"""
        return MONTH.sub(f"{self.year}年{month}月", self.template, count=1)


MONTH = re.compile(r"(?<!\d)(\d{4})\s*年\s*(0?[1-9]|1[0-2])\s*月")
FOLLOWUP = re.compile(r"(?:那|那么|换成)?\s*(0?[1-9]|1[0-2])\s*月\s*(?:呢|怎么样)?[？?。]?")
METRIC = re.compile(r"销售额|订单|退款|实付|净额|金额|营收")


def resolve_question(topic: MonthTopic | None, question: str) -> str | None:
    """按已确认主题补全单月追问。缺少前文时返回 None，其他问题保留原文。"""
    followup = FOLLOWUP.fullmatch(question.strip())
    if not followup:
        return question
    return topic.resolve(int(followup[1])) if topic else None


class AgentMemory:
    def __init__(self):
        self.conversation = ConversationMemory()
        self.business = BusinessMemory()
        self.execution = ExecutionMemory()
        self.topics = {}

    history = property(lambda self: self.conversation.history)
    results = property(lambda self: self.execution.results)
    pending_comparison = property(lambda self: self.business.has_pending)

    def resolve(self, conv_id, question):
        """仅处理单月简短追问。缺少前文时返回 None，避免跨会话猜测。"""
        return resolve_question(self.topics.get(conv_id), question)

    def confirm(self, conv_id, question):
        """只继承成功查询中唯一明确的年月。多月对比和单日问题不套用。"""
        self.topics.pop(conv_id, None)
        match = MONTH.search(question)
        if (match and METRIC.search(question) and len(re.findall(r"\d+\s*月", question)) == 1
                and not re.match(r"\s*\d", question[match.end():])):
            self.topics[conv_id] = MonthTopic(match[1], question)

    def release(self, context):
        """在线请求完成即释放结果行，保留会话主题和有限历史。"""
        self.execution.release(context)
