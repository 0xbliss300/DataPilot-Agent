"""聚合三类记忆，保留单月模板和旧版读取接口。"""
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
import logging
import re
import sys

from .business_memory import BusinessMemory
from .conversation_memory import ConversationMemory
from .execution_memory import ExecutionMemory


_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class MonthTopic:
    year: str
    template: str
    permission_version: str = "orders-refunds-v1"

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
        self._execution_scopes = {}
        self.topics = {}

    history = property(lambda self: self.conversation.history)
    results = property(lambda self: self.execution.results)
    pending_comparison = property(lambda self: self.business.has_pending)

    def resolve(self, conv_id, question):
        """仅处理单月简短追问。缺少前文时返回 None，避免跨会话猜测。"""
        return resolve_question(self.topics.get(conv_id), question)

    def confirm(self, conv_id, question, *, permission_version="orders-refunds-v1"):
        """只继承成功查询中唯一明确的年月。多月对比和单日问题不套用。"""
        self.topics.pop(conv_id, None)
        match = MONTH.search(question)
        if (match and METRIC.search(question) and len(re.findall(r"\d+\s*月", question)) == 1
                and not re.match(r"\s*\d", question[match.end():])):
            self.topics[conv_id] = MonthTopic(match[1], question, permission_version)

    @contextmanager
    def execution_scope(self, context, *, release_span=nullcontext):
        """最外层编排持有执行缓存，嵌套规划沿用同一根的所有权。"""
        key = (context.conv_id, context.root_request_id)
        if key in self._execution_scopes:
            yield
            return
        self._execution_scopes[key] = {}
        try:
            yield
        finally:
            caches = self._execution_scopes.pop(key)
            self.release(context, standalone=True, extra=caches.values(), release_span=release_span)

    def scoped_execution(self, context, execution):
        """若上层编排持有同根作用域，由它统一清理每份执行缓存。"""
        caches = self._execution_scopes.get((context.conv_id, context.root_request_id))
        if caches is None:
            return None
        if execution is self.execution:
            return execution
        return caches.setdefault(id(execution.results), execution)

    def release(self, context, *, standalone=False, extra=(), release_span=nullcontext):
        """请求完成即释放执行缓存，保留会话主题和有限历史。"""
        stack = ExitStack()
        try:
            stack.enter_context(release_span())
        except Exception:
            _LOG.warning("无法启动执行缓存释放追踪")

        # 追踪可以记录清理异常，但清理结果由业务代码决定。
        cleanup_error = (None, None, None)
        try:
            self.execution.release(context, standalone=standalone)
            for execution in extra:
                if execution is not self.execution:
                    execution.release(context, standalone=standalone)
        except BaseException:
            cleanup_error = sys.exc_info()
            raise
        finally:
            try:
                stack.__exit__(*cleanup_error)
            except Exception:
                _LOG.warning("无法结束执行缓存释放追踪")
