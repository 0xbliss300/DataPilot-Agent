"""向角色提供本次候选的只读执行视图，不暴露编排器内部状态。"""
from dataclasses import dataclass
from typing import Callable

from .context import AgentContext
from .errors import AgentLifecycleError, AgentReviewError
from ..action.base import Action, ActionOutput


@dataclass(frozen=True)
class AgentRuntime:
    context: AgentContext
    attempt: int
    candidate_id: str
    check_budget: Callable[[], None]
    execute_action: Callable[[Action, object], ActionOutput]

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
