"""编排入口重入和主模型调用统计回归。"""
import unittest

from datapilot_agent.agents.main_agent import MainAgent
from datapilot_agent.agents.planner import PlannerAgent, complete
from datapilot_agent.core.config import ModelConfig
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.errors import AgentLifecycleError
from tests.test_team import SessionCase


class MainOrchestrationTest(SessionCase):
    def test_emit_cannot_reenter_same_main_agent_and_exception_releases_entry(self):
        class Client:
            def complete(self, messages, *, tools):
                return {"content": "正常回复"}, []

        session = self.session()
        agent = MainAgent(Client(), session)

        def interrupt(*_):
            with self.assertRaises(AgentLifecycleError):
                agent.receive(("嵌套问题", lambda *_: None))
            raise LookupError("事件回调异常")

        with self.assertRaisesRegex(LookupError, "事件回调异常"):
            agent.receive(("第一个问题", interrupt))
        self.assertEqual(agent.history, [])
        result = agent.receive(("第二个问题", lambda *_: None))
        self.assertEqual((result["reply"], result["main_calls"]), ("正常回复", 1))
        self.assertEqual([item["content"] for item in agent.history], ["第二个问题", "正常回复"])


class PlannerOrchestrationTest(unittest.TestCase):
    def test_emit_cannot_reset_running_planner(self):
        class Tool:
            def receive(self, question):
                return {"reason": "SUCCESS", "table": {"rows": [["2025-03", "2"]]}}

        plan = {"start": "2025-03", "end": "2025-03", "steps": ["orders"]}
        results = []
        attempted = False

        def emit(name, _):
            nonlocal attempted
            if name == "VerifierAgent" and not attempted:
                attempted = True
                with self.assertRaises(AgentLifecycleError):
                    planner.receive(plan)
                self.assertEqual(planner._budget_guard.tool_calls, 1)

        planner = PlannerAgent(object(), Tool(), emit, results)
        self.assertIn("2 单", planner.receive(plan))
        self.assertEqual(len(results), 1)

    def test_failed_generation_does_not_reuse_previous_token_usage(self):
        class Client:
            provider, model, prompt_version = "openai", "test", "main-v1"
            last_usage = (12, 6)

            def complete(self, messages, *, tools):
                raise RuntimeError("模型异常")

        context = AgentContext("conv", "request", model=ModelConfig("openai", "test", "main-v1", 10))
        event = {"input_tokens": None, "output_tokens": None}
        with self.assertRaisesRegex(RuntimeError, "模型异常"):
            complete(Client(), [], context, lambda: 0, event, tools=True, client_prompt="main-v1")
        self.assertTrue(event["executed"])
        self.assertEqual((event["input_tokens"], event["output_tokens"]), (None, None))
