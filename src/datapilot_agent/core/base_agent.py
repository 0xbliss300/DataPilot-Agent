import inspect

from .agent import Agent
from .message import AgentReviewInfo
from .middleware import BudgetGuardMiddleware, ContractGuardMiddleware, PermissionGuardMiddleware
from .team import AgentTeam
from ..action.sql_action import SQLAction
from ..llm.base import BaseLLMClient


def _has_explicit_param(fn, name: str) -> bool:
    try:
        param = inspect.signature(fn).parameters.get(name)
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


class ConversableAgent(Agent):
    def bind(self, context, memory, client: BaseLLMClient, action: SQLAction, renderer, *middleware):
        """绑定本次请求使用的客户端、动作和中间件。"""
        self.context, self.memory, self.client = context, memory, client
        self.action, self.renderer = action, renderer
        defaults = []
        if not any(isinstance(m, BudgetGuardMiddleware) for m in middleware):
            defaults.append(BudgetGuardMiddleware())
        if not any(isinstance(m, ContractGuardMiddleware) for m in middleware):
            defaults.append(ContractGuardMiddleware())
        if not any(isinstance(m, PermissionGuardMiddleware) for m in middleware):
            defaults.append(PermissionGuardMiddleware())
        self.middleware = (*defaults, *middleware)
        return self

    def build(self):
        if not self.context.conv_id or not self.context.request_id:
            raise ValueError("Missing session identifiers")
        self.team = AgentTeam(self)
        return self

    def receive(self, request):
        """旧入口和 ChatSession 共用 Team，避免内外两层生成循环。"""
        return self.team.run(request)

    def thinking(self, request, *, timeout=None):
        if timeout is not None and _has_explicit_param(self.client.generate, "timeout"):
            return self.client.generate(request, timeout=timeout)
        return self.client.generate(request)

    def act(self, response, *, state=None, span=None, clock=None):
        return self.action.run(self.context, response.sql, state=state, span=span, clock=clock)

    def review(self, output):
        return AgentReviewInfo(True)
