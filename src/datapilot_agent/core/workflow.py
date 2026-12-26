"""通用单动作流程。复杂编排单独实现 run，避免嵌套重试。"""
from contextlib import contextmanager
from inspect import signature
from typing import Protocol

from .agent_runtime import AgentRuntime
from .errors import AgentBindingError, AgentReviewError, ContractViolationError
from .middleware import BudgetGuardMiddleware, extract_usage, stage_budget
from ..action.executor import ActionExecutor


class AgentWorkflow(Protocol):
    def run(self, request): ...


class SingleActionWorkflow:
    def __init__(self, agent):
        self.agent = agent
        self.context, self.pipeline = agent.context, agent.pipeline
        self.clock = agent.bindings.clock
        self.guard = self.pipeline.get(BudgetGuardMiddleware)
        self.executor = ActionExecutor(self.pipeline)
        if not isinstance(agent.request_type, type):
            raise AgentBindingError("请声明请求类型")
        if agent.requires_model:
            if not isinstance(agent.response_type, type):
                raise AgentBindingError("请声明模型响应类型")
            try:
                signature(agent.client.generate).bind(object(), timeout=1)
            except (TypeError, ValueError) as exc:
                raise AgentBindingError("模型客户端必须接受 timeout") from exc
            self._check_identity()
        try:
            self.executor.register(agent.action, agent.input_type, agent.output_type)
        except (TypeError, ValueError) as exc:
            raise AgentBindingError("动作注册失败，请检查名称和输入输出类型") from exc

    @contextmanager
    def _span(self, stage):
        with self.pipeline.around(self.context, stage, agent=self.agent.trace_name) as event:
            try:
                yield event
            except Exception as exc:
                decision = self.pipeline.classify_error(self.context, stage, exc)
                event.update(status=decision.status, error_code=decision.code)
                raise

    def _check(self):
        self.guard.check_budget(self.context)

    def _check_identity(self):
        ctx, client = self.context, self.agent.client
        if (getattr(client, "provider", None) != ctx.provider
                or getattr(client, "model", None) != ctx.model_version
                or getattr(client, "prompt_version", None) != ctx.prompt_version):
            raise ContractViolationError("MODEL_MISMATCH")

    def _think(self, request, root):
        with self._span("agent.thinking") as event:
            event["executed"] = False
            self._check_identity()
            self.pipeline.before(self.context, request)
            with stage_budget(self.context, self.context.llm_timeout, self.clock) as timeout:
                event.update(executed=True, stage_timeout=timeout)
                root["llm_calls"] = 1
                response = self.agent.thinking(request, timeout=timeout)
            # 异常或超时时客户端可能仍保存上一轮用量。
            event["input_tokens"], event["output_tokens"] = extract_usage(self.agent.client)
            self._check_identity()
            if type(response) is not self.agent.response_type:
                raise ContractViolationError("INVALID_RESPONSE")
            self.pipeline.after(self.context, response)
            return response

    def _act(self, value):
        def execute(action, payload):
            return self.executor.execute(self.context, action, payload, stage="agent.act", attempt=1)

        with self._span("agent.act") as event:
            output = AgentRuntime.run_act(self.agent, value, execute=execute, check_budget=self._check)
            event.update(status=output.status.value, error_code=output.error_code)
            return output

    def run(self, request):
        """执行一次完整生命周期，非成功状态直接返回，不触发重试或记忆写入。"""
        self.pipeline.reset()
        try:
            with self._span("request") as root:
                root.update(llm_calls=0, sql_calls=0, probe_calls=0)
                try:
                    self._check()
                    value = self._think(request, root) if self.agent.requires_model else request
                    output = self._act(value)
                    if output.status != "success":
                        root.update(status=output.status.value, error_code=output.error_code)
                        return output
                    with self._span("agent.review"):
                        self._check()
                        review = self.agent.review(output.data)
                        self._check()
                        if not review.approved:
                            raise AgentReviewError("动作结果未通过业务检查")
                    with self._span("agent.finalize"):
                        self._check()
                        reply = self.agent.finalize(output)
                        self._check()
                        return reply
                finally:
                    root["tool_calls"] = self.guard.tool_calls
        finally:
            self.pipeline.reset()
