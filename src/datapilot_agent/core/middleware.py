from contextlib import nullcontext


class AgentMiddleware:
    def around(self, context, stage):
        return nullcontext()

    def before(self, context, request):
        pass

    def after(self, context, response):
        pass


class TracingMiddleware(AgentMiddleware):
    def __init__(self, tracer):
        self.tracer = tracer

    def around(self, context, stage):
        return self.tracer.span(context.request_id, stage, source=context.source)


class BudgetGuardMiddleware(AgentMiddleware):
    def before(self, context, request):
        if not 1 <= request.attempt <= context.max_attempts <= 3:
            raise ValueError("Budget exceeded")


class ContractGuardMiddleware(AgentMiddleware):
    def before(self, context, request):
        if (request.request_id != context.request_id or request.model_version != context.model_version
                or request.dialect != "sqlite" or not request.schema or not request.rules
                or (request.attempt == 1) != (request.feedback is None)):
            raise ValueError("INVALID_INPUT")

    def after(self, context, response):
        if response.finish_reason != "stop":
            raise ValueError("TRUNCATED")
        if (response.request_id != context.request_id or response.model_version != context.model_version
                or not response.sql.strip() or response.source != context.source):
            raise ValueError("Invalid generation response")
