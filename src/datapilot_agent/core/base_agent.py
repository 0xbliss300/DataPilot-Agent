from contextlib import ExitStack
from dataclasses import replace
from .agent import Agent
from ..resource.base import QueryError
from ..action.base import Action
from ..llm.base import BaseLLMClient
from .message import AgentMessage, AgentReviewInfo
from .middleware import BudgetGuardMiddleware, ContractGuardMiddleware


class ConversableAgent(Agent):
    def bind(self, context, memory, client: BaseLLMClient, action: Action, renderer, *middleware):
        self.context, self.memory, self.client = context, memory, client
        self.action, self.renderer = action, renderer
        self.middleware = (BudgetGuardMiddleware(), ContractGuardMiddleware(), *middleware)
        return self

    def build(self):
        if not self.context.conv_id or not self.context.request_id:
            raise ValueError("Missing session identifiers")
        return self

    def receive(self, request):
        history = self.memory.history[self.context.conv_id]
        history.append(AgentMessage("user", request.question))
        reply = self.generate_reply(request)
        history.append(reply)
        return reply

    def thinking(self, request):
        return self.client.generate(request)

    def act(self, response):
        return self.action.run(self.context, response.sql)

    def review(self, output):
        return AgentReviewInfo(True)

    def generate_reply(self, request):
        failures = set()
        while True:
            with ExitStack() as stack:
                for guard in self.middleware:
                    stack.enter_context(guard.around(self.context, "attempt"))
                    guard.before(self.context, request)
                response = self.thinking(request)
                for guard in self.middleware:
                    guard.after(self.context, response)
                hint = "请检查查询"
                try:
                    output = self.act(response)
                except QueryError as exc:
                    review = AgentReviewInfo(False, "SQL_ERROR")
                    hint = str(exc)[:200]
                else:
                    review = self.review(output)
                if review.approved:
                    return AgentMessage("analyst", self.renderer.run(output), review)
                key = response.sql, review.code
                if key in failures:
                    raise RuntimeError("Repeated SQL and review error")
                if request.attempt >= self.context.max_attempts:
                    raise ValueError("查询未通过检查，请换个问法")
                failures.add(key)
                request = replace(request, attempt=request.attempt+1,
                                  feedback=dict(previous_sql=response.sql, code=review.code,
                                                hint=hint))
