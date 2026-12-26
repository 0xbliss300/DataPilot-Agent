"""结构化文本模型与显式授权的动作，完全不依赖 SQL 输入、输出和数据库。"""
from dataclasses import dataclass
from unittest import TestCase
from unittest.mock import patch

from datapilot_agent.action.base import ActionOutput
from datapilot_agent.core.agent_types import AgentLifecycle
from datapilot_agent.core.base_agent import ConversableAgent
from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.errors import (
    AgentBindingError, AgentLifecycleError, AgentReviewError, ContractViolationError,
)
from datapilot_agent.core.message import AgentReviewInfo
from datapilot_agent.core.middleware import (
    AgentMiddleware, BudgetGuardMiddleware, PermissionGuardMiddleware, TracingMiddleware,
)
from datapilot_agent.memory import AgentMemory
from datapilot_agent.tracer.tracer import Tracer


@dataclass(frozen=True)
class TextRequest:
    request_id: str = "req"
    model_version: str = "text-v1"
    question: str = "保密的演示问题"


@dataclass(frozen=True)
class TextResponse:
    content: str
    request_id: str = "req"
    model_version: str = "text-v1"
    source: str = "mock"
    finish_reason: str = "stop"


class Client:
    model, provider, prompt_version = "text-v1", "mock", "text-template"
    last_usage = (4, 2)

    def __init__(self):
        self.timeouts = []
        self.response = TextResponse(" 演示回复 ")

    def generate(self, request, *, timeout):
        self.timeouts.append(timeout)
        return self.response


class TextAction:
    name = "text.trim"

    def run(self, context, payload):
        return ActionOutput.success(payload.strip())


class TextAgent(ConversableAgent[TextRequest, ActionOutput[str]]):
    request_type, response_type = TextRequest, TextResponse
    input_type = output_type = str
    requires_model = True

    def act(self, response, *, runtime):
        return runtime.execute_action(self.action, response.content)

    def review(self, output):
        return AgentReviewInfo(bool(output))


class Recorder(AgentMiddleware):
    def __init__(self):
        self.events = []

    def before(self, context, request):
        self.events.append("before")

    def after(self, context, response):
        self.events.append("after")

    def before_action(self, context, call):
        self.events.append("before_action")

    def after_action(self, context, call):
        self.events.append("after_action")

    def on_error(self, context, stage, exc):
        self.events.append("error")


class TextTest(TestCase):
    def setUp(self):
        self.now = 10
        self.clock = lambda: self.now
        self.ctx = AgentContext("conv", "req", "text-v1", prompt_version="text-template",
                                budget=TimeBudget(10, 12))
        self.tracer = Tracer(clock=self.clock)
        self.client, self.action, self.memory = Client(), TextAction(), AgentMemory()
        self.recorder = Recorder()

    def agent(self, *hooks):
        return TextAgent().bind(
            self.ctx, self.memory, self.client, self.action,
            PermissionGuardMiddleware(allowed_actions={"text.trim"}),
            TracingMiddleware(self.tracer), self.recorder, *hooks, clock=self.clock,
        ).build()

    def test_text_lifecycle(self):
        agent = self.agent(BudgetGuardMiddleware(clock=self.clock))
        result = agent.generate_reply(TextRequest())
        self.assertEqual(result.data, "演示回复")
        self.assertEqual(self.client.timeouts, [2])
        self.assertEqual(self.recorder.events, ["before", "after", "before_action", "after_action"])
        self.assertEqual([s["stage"] for s in self.tracer.spans],
                         ["agent.thinking", "agent.act", "agent.review", "agent.finalize", "request"])
        summary = self.tracer.summaries[-1]
        self.assertEqual((summary["total_model_calls"], summary["sql_model_calls"], summary["total_tokens"]),
                         (1, 0, 6))
        self.assertNotIn("演示", str(self.tracer.spans))

    def test_model_binding(self):
        for client in (None, object(), type("Untimed", (), {"generate": lambda self, req: None})()):
            self.client = client
            with self.assertRaises(AgentBindingError):
                self.agent()

    def test_contract_denies_identity_drift(self):
        agent = self.agent()
        with self.assertRaises(AgentBindingError):
            agent.receive(TextRequest("other"))
        with self.assertRaises(ContractViolationError):
            agent.receive(TextRequest(model_version="invalid"))
        self.client.prompt_version = "other"
        with self.assertRaises(ContractViolationError):
            agent.receive(TextRequest())
        self.assertFalse(self.client.timeouts)
        self.client.prompt_version = "text-template"
        for response in (TextResponse("x", source="other"), TextResponse("x", finish_reason="length"),
                         TextResponse("x", request_id="other"), object()):
            self.client.response = response
            with self.assertRaises(ContractViolationError):
                agent.receive(TextRequest())
        self.assertNotIn("before_action", self.recorder.events)

    def test_failed_model_call_does_not_reuse_usage(self):
        agent = self.agent()
        agent.receive(TextRequest())
        with patch.object(self.client, "generate", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            agent.receive(TextRequest())
        summary = self.tracer.summaries[-1]
        self.assertEqual(summary["total_model_calls"], 1)
        self.assertIsNone(summary["total_tokens"])
        self.assertEqual(summary["usage_reported_calls"], 0)

    def test_model_timeout_no_action(self):
        agent = self.agent()
        def slow(request, *, timeout):
            self.now += timeout
            return TextResponse("late")
        self.client.generate = slow
        with self.assertRaises(TimeoutError):
            agent.receive(TextRequest())
        self.assertEqual(self.recorder.events, ["before", "error"])
        self.assertEqual(agent.lifecycle, AgentLifecycle.BUILT)
        self.assertEqual(self.tracer.spans[-1]["error_code"], "TIMEOUT")

    def test_review_and_reentrant_recovery(self):
        agent = self.agent()
        self.client.response = TextResponse("  ")
        with self.assertRaises(AgentReviewError):
            agent.receive(TextRequest())
        self.assertNotIn("agent.finalize", [s["stage"] for s in self.tracer.spans])
        self.client.response = TextResponse("ok")
        with patch.object(agent, "review", side_effect=lambda value: agent.receive(TextRequest())):
            with self.assertRaises(AgentLifecycleError):
                agent.receive(TextRequest())
        self.assertEqual(agent.receive(TextRequest()).data, "ok")

    def test_action_terminal_status_no_retry(self):
        agent = self.agent()
        for result in (ActionOutput.need_clarification(), ActionOutput.unsupported(),
                       ActionOutput.denied(), ActionOutput.failure("INVALID_INPUT", retryable=True)):
            with patch.object(self.action, "run", return_value=result) as run, patch.object(agent, "review") as review:
                self.assertIs(agent.receive(TextRequest()), result)
                run.assert_called_once()
                review.assert_not_called()
                self.assertEqual(self.tracer.spans[-1]["status"], result.status)

    def test_default_deny_and_single_execution(self):
        agent = TextAgent().bind(self.ctx, self.memory, self.client, self.action, clock=self.clock).build()
        with patch.object(self.action, "run") as run:
            self.assertEqual(agent.receive(TextRequest()).status, "denied")
            run.assert_not_called()
        agent = self.agent()
        def twice(value, *, runtime):
            runtime.execute_action(self.action, value.content)
            return runtime.execute_action(self.action, value.content)
        with patch.object(agent, "act", side_effect=twice), patch.object(
                self.action, "run", wraps=self.action.run) as run:
            with self.assertRaises(AgentLifecycleError):
                agent.receive(TextRequest())
            run.assert_called_once()

    def test_deadline_after_action_or_finalize(self):
        for method in ("act", "finalize"):
            self.now = 10
            agent = self.agent()
            original = getattr(agent, method)
            def slow(*args, **kwargs):
                result = original(*args, **kwargs)
                self.now = 12
                return result
            with patch.object(agent, method, side_effect=slow), self.assertRaises(TimeoutError):
                agent.receive(TextRequest())
            self.assertEqual(self.tracer.spans[-1]["error_code"], "TIMEOUT")
            self.assertEqual(agent.lifecycle, AgentLifecycle.BUILT)

    def test_malformed_action_result_and_invalid_registration(self):
        agent = self.agent()
        with patch.object(self.action, "run", return_value=ActionOutput.success(123)):
            with self.assertRaises(TypeError):
                agent.receive(TextRequest())
        with patch.object(TextAgent, "output_type", None):
            with self.assertRaises(AgentBindingError):
                self.agent()

    def test_denial_cannot_be_replaced(self):
        agent = self.agent()
        def invalid(value, *, runtime):
            runtime.execute_action(TextAction(), value.content)
            return ActionOutput.success("伪造回复")
        with patch.object(agent, "act", side_effect=invalid), self.assertRaises(AgentReviewError):
            agent.receive(TextRequest())
        self.assertNotIn("before_action", self.recorder.events)
