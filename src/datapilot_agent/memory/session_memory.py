"""聚合三类记忆，保留单月模板和旧版读取接口。"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
import logging
import re
import sys
from typing import TYPE_CHECKING

from .base import MONTH, BusinessReader, BusinessStore, MonthTopic
from .business_memory import BusinessMemory, BusinessView
from .conversation_memory import ConversationMemory
from .execution_memory import ExecutionMemory
from .types import BusinessState, PendingClarification

if TYPE_CHECKING:
    from ..core.context import AgentContext


_LOG = logging.getLogger(__name__)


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
        self._business: BusinessStore = BusinessMemory()
        self._business_view: BusinessReader = BusinessView(self._business)
        self.execution = ExecutionMemory()
        self._execution_scopes = {}

    history = property(lambda self: self.conversation.history)
    results = property(lambda self: self.execution.results)
    pending_comparison = property(lambda self: self._business.has_pending)

    @property
    def business(self) -> BusinessReader:
        """返回澄清和兼容读取所用的业务接口。"""
        return self._business_view

    @property
    def topics(self):
        """旧接口查询已确认的复杂单月模板。"""
        return self._business.topics

    def restore(self, conv_id, confirmation, turns):
        """只恢复已校验的确认条件和历史消息，执行缓存始终为空。"""
        self._business.commit(conv_id, confirmation)
        for turn in turns:
            self.conversation.append(conv_id, **turn)

    def resolve(self, conv_id, question):
        """仅处理单月简短追问。缺少前文时返回 None，避免跨会话猜测。"""
        return resolve_question(self.business.snapshot(conv_id).topic, question)

    def confirm_result(self, context, state, *, status, verified, check_budget, span, fallback_question=""):
        """两个编排入口共用确认条件。未验证、失败或子请求保留原快照和待补字段。"""
        if context.parent_request_id is not None or status != "SUCCESS" or not verified:
            return False
        with span():
            check_budget()
            self.commit_business(context, state, fallback_question=fallback_question)
        return True

    def commit_business(self, context: AgentContext, state: BusinessState | None, *,
                        fallback_question: str = "") -> None:
        """根请求成功后替换快照，单月原文可保留复杂条件。权限版本不匹配时抛 ValueError。"""
        if context.parent_request_id is not None:
            return
        if state is not None:
            self._check_business_permission(context, state)
        confirmation: BusinessState | MonthTopic | None = state
        if state is None and fallback_question:
            match = MONTH.search(fallback_question)
            if (match and METRIC.search(fallback_question)
                    and len(re.findall(r"\d+\s*月", fallback_question)) == 1
                    and not re.match(r"\s*\d", fallback_question[match.end():])):
                confirmation = MonthTopic(match[1], fallback_question, context.permission_version)
        self._business.commit(context.conv_id, confirmation)

    def save_pending(self, context: AgentContext, pending: PendingClarification) -> None:
        """记录根请求的待补条件。权限版本不匹配时抛 ValueError。"""
        if context.parent_request_id is None:
            self._check_business_permission(context, pending.state)
            self._business.save_pending(context.conv_id, pending)

    def cancel_pending(self, context: AgentContext) -> None:
        """取消根请求的待补充条件，保留上次确认结果。"""
        if context.parent_request_id is None:
            self._business.cancel_pending(context.conv_id)

    @staticmethod
    def _check_business_permission(context: AgentContext, state: BusinessState) -> None:
        if state.permission_version and state.permission_version != context.permission_version:
            raise ValueError("业务条件的授权版本与请求不匹配")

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
        if execution.store_identity == self.execution.store_identity:
            return self.execution
        return caches.setdefault(execution.store_identity, execution)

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
            for execution in (self.execution, *(item for item in extra if item is not self.execution)):
                try:
                    execution.release(context, standalone=standalone)
                except BaseException:
                    # 首个清理异常交还调用方，其余缓存仍完成释放。
                    if cleanup_error[1] is None:
                        cleanup_error = sys.exc_info()
            if cleanup_error[1] is not None:
                raise cleanup_error[1].with_traceback(cleanup_error[2])
        finally:
            try:
                stack.__exit__(*cleanup_error)
            except Exception:
                _LOG.warning("无法结束执行缓存释放追踪")
