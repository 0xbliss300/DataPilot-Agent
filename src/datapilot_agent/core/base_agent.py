from .agent import Agent
from .message import AgentReviewInfo
from .middleware import BudgetGuardMiddleware, ContractGuardMiddleware
from .team import AgentTeam
from ..action.sql_action import SQLAction
from ..llm.base import BaseLLMClient


class ConversableAgent(Agent):
    def bind(self, context, memory, client: BaseLLMClient, action: SQLAction, renderer, *middleware):
        """绑定本次请求使用的客户端、动作和中间件。"""
        self.context, self.memory, self.client = context, memory, client
        self.action, self.renderer = action, renderer
        self.middleware = (BudgetGuardMiddleware(), ContractGuardMiddleware(), *middleware)
        return self

    def build(self):
        if not self.context.conv_id or not self.context.request_id:
            raise ValueError("Missing session identifiers")
        self.team = AgentTeam(self)
        return self

    def receive(self, request):
        """旧入口和 ChatSession 共用 Team，避免内外两层生成循环。"""
        return self.team.run(request)

    def thinking(self, request):
        return self.client.generate(request)

    def act(self, response, *, state=None, span=None):
        return self.action.run(self.context, response.sql, state=state, span=span)

    def review(self, output):
        return AgentReviewInfo(True)
