"""向角色提供本次候选的只读执行视图，不暴露编排器内部状态。"""
from dataclasses import dataclass
from inspect import signature
from typing import Callable

from .context import AgentContext
from .errors import AgentBindingError, AgentLifecycleError, AgentReviewError
from .message import AgentReviewInfo
from .middleware import extract_usage, stage_budget
from ..action.base import Action, ActionOutput


@dataclass(frozen=True)
class AgentRuntime:
    context: AgentContext
    attempt: int
    candidate_id: str
    check_budget: Callable[[], None]
    execute_action: Callable[[Action, object], ActionOutput]

    @staticmethod
    def validate_generate(generate, *, allow_untimed=False) -> bool:
        """校验一次请求调用形状，返回客户端是否接收 timeout 秒数。"""
        try:
            call = signature(generate)
        except (TypeError, ValueError) as exc:
            raise AgentBindingError("无法识别模型调用协议") from exc
        try:
            call.bind(object(), timeout=1)
        except TypeError as exc:
            if not allow_untimed:
                raise AgentBindingError("模型客户端必须接受 timeout") from exc
            try:
                call.bind(object())
            except TypeError as bind_exc:
                raise AgentBindingError("模型调用签名与生成协议不符") from bind_exc
            return False
        return True

    @staticmethod
    def run_thinking(agent, request, *, clock, event, on_start):
        """执行有时间预算的模型调用，只有正常完成才读取本次用量。"""
        context = agent.context
        with stage_budget(context, context.llm_timeout, clock) as timeout:
            event.update(executed=True, stage_timeout=timeout)
            on_start(timeout)
            response = agent.thinking(request, timeout=timeout)
        event["input_tokens"], event["output_tokens"] = extract_usage(agent.client)
        return response

    @staticmethod
    def run_review(agent, result, *, check_budget) -> AgentReviewInfo:
        """在预算内复核成功动作的数据，并要求明确的布尔结论。"""
        check_budget()
        review = agent.review(result)
        check_budget()
        if type(review) is not AgentReviewInfo or type(review.approved) is not bool or type(review.code) is not str:
            raise AgentReviewError("复核必须返回有效的 AgentReviewInfo")
        return review

    @staticmethod
    def run_finalize(agent, reply, *, check_budget):
        """在预算内完成成功结果，由流程决定回复的业务类型。"""
        check_budget()
        result = agent.finalize(reply)
        check_budget()
        return result

    @classmethod
    def run_act(cls, agent, value, *, execute, check_budget, attempt=1, candidate_id=""):
        """一次 act 只发放一次执行机会，退出即失效，角色不能覆盖权限拒绝结果。"""
        available = True
        result = None

        def once(action, payload):
            nonlocal available, result
            if not available:
                raise AgentLifecycleError("本轮动作执行入口已失效")
            available = False
            check_budget()
            result = execute(action, payload)
            return result

        runtime = cls(agent.context, attempt, candidate_id, check_budget, once)
        try:
            check_budget()
            output = agent.act(value, runtime=runtime)
            check_budget()
            if not isinstance(output, ActionOutput) or output is not result:
                raise AgentReviewError("请返回本轮动作执行结果")
            return output
        finally:
            available = False
