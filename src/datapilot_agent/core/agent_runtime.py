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
    def validate_generate(generate, *, allow_untimed=False, **options) -> bool:
        """校验一次请求调用形状，返回客户端是否接收 timeout 秒数。"""
        try:
            call = signature(generate)
        except (TypeError, ValueError) as exc:
            raise AgentBindingError("无法识别模型调用协议") from exc
        try:
            call.bind(object(), timeout=1, **options)
        except TypeError as exc:
            if not allow_untimed:
                raise AgentBindingError("模型客户端必须接受 timeout") from exc
            try:
                call.bind(object(), **options)
            except TypeError as bind_exc:
                raise AgentBindingError("模型调用签名与生成协议不符") from bind_exc
            return False
        return True

    @staticmethod
    def call_model(context, client, invoke, *, clock, event, on_start=None):
        """模型阶段统一计次。迟到响应与异常退出都不读取客户端残留用量。"""
        event.update(executed=False, input_tokens=None, output_tokens=None, model_verified=False)
        with stage_budget(context, context.llm_timeout, clock) as timeout:
            event.update(executed=True, stage_timeout=timeout, stage_timeout_ms=round(timeout * 1000, 3))
            if on_start:
                on_start(timeout)
            response = invoke(timeout)
        event["input_tokens"], event["output_tokens"] = extract_usage(client)
        event["model_verified"] = getattr(client, "model_verified", False) is True
        return response

    @staticmethod
    def run_thinking(agent, request, *, clock, event, on_start):
        return AgentRuntime.call_model(
            agent.context, agent.client, lambda timeout: agent.thinking(request, timeout=timeout),
            clock=clock, event=event, on_start=on_start,
        )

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
