"""覆盖单实例的请求认领、相同请求回放和失败恢复。"""
from dataclasses import dataclass, replace
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from datapilot_agent.action.tool_action import ToolAction, ToolInput
from datapilot_agent.agents.date_agent import DateAgent, DateRequest, ToolAgent
from datapilot_agent.core.agent_types import AgentLifecycle
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.errors import AgentBindingError, AgentLifecycleError
from datapilot_agent.core.middleware import PermissionGuardMiddleware
from datapilot_agent.memory import AgentMemory
from datapilot_agent.resource.tool import date_tools
from tests.test_non_sql_agent import Client, TextAction, TextAgent, TextRequest


class RequestScopeTests(TestCase):
    def bind_tool(self, role):
        return role().bind(AgentContext("conv", "req", "mock"), AgentMemory(),
                           action=ToolAction(date_tools()))

    def test_date_can_replay_but_rejects_different_payload(self):
        agent = self.bind_tool(DateAgent).build()
        req = DateRequest("2025-01", 1)
        self.assertEqual(agent.receive(req).data.value.month, "2025-02")
        previous_state = agent.state
        with self.assertRaises(AgentBindingError):
            agent.receive(replace(req, offset=2))
        self.assertIs(agent.state, previous_state)
        self.assertEqual(agent.receive(replace(req)).data.value.month, "2025-02")

    def test_mutating_reused_tool_arguments_does_not_change_scope(self):
        agent = self.bind_tool(ToolAgent).build()
        req = ToolInput("month_offset", {"month": "2025-01", "offset": 1})
        self.assertEqual(agent.receive(req).data.value.month, "2025-02")
        for changed_offset in (2, True):
            req.arguments["offset"] = changed_offset
            with self.assertRaises(AgentBindingError):
                agent.receive(req)
        self.assertEqual(agent.receive(ToolInput(req.name, {"offset": 1, "month": "2025-01"}))
                         .data.value.month, "2025-02")

    def test_nested_arguments_are_independent_of_workflow_and_caller(self):
        agent = self.bind_tool(ToolAgent).build()
        req = ToolInput("demo", {"items": [{"offset": 1}]})

        def run(payload):
            payload.arguments["items"][0]["offset"] = 2

        with patch.object(agent.workflow, "run", side_effect=run) as workflow:
            agent.receive(req)
            self.assertEqual(req.arguments["items"], [{"offset": 1}])
            agent.receive(req)
            req.arguments["items"][0]["offset"] = 2
            with self.assertRaises(AgentBindingError):
                agent.receive(req)
            self.assertEqual(workflow.call_count, 2)

    def test_same_id_only_allows_same_request_and_bad_id_does_not_claim(self):
        client = Client()
        agent = TextAgent().bind(
            AgentContext("conv", "req", "text-v1", prompt_version="text-template"),
            AgentMemory(), client, TextAction(),
            PermissionGuardMiddleware(allowed_actions={"text.trim"}),
        ).build()
        req = TextRequest()
        with self.assertRaises(AgentBindingError):
            agent.receive(replace(req, request_id="other"))
        self.assertEqual(agent.receive(req).data, "演示回复")
        with self.assertRaises(AgentBindingError):
            agent.receive(replace(req, question="另一个问题"))
        self.assertEqual(len(client.timeouts), 1)

    def test_workflow_failure_allows_retry_of_claimed_request(self):
        agent = self.bind_tool(DateAgent).build()
        req = DateRequest("2025-01", 1)
        with patch.object(agent.workflow, "run", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                agent.receive(req)
        self.assertEqual(agent.lifecycle, AgentLifecycle.BUILT)
        with self.assertRaises(AgentBindingError):
            agent.receive(replace(req, offset=2))
        self.assertEqual(agent.receive(replace(req)).data.value.month, "2025-02")

    def test_custom_request_without_value_key_is_accepted_once(self):
        class Request:
            pass

        class TestAgent(DateAgent):
            request_type = Request

        agent = self.bind_tool(TestAgent).build()
        with patch.object(agent.workflow, "run", return_value=None) as workflow:
            req = Request()
            agent.receive(req)
            with self.assertRaises(AgentBindingError):
                agent.receive(req)
            workflow.assert_called_once()

    def test_concurrent_request_is_rejected_during_id_validation(self):
        started, release = Event(), Event()

        @dataclass(frozen=True)
        class Request:
            @property
            def request_id(self):
                started.set()
                if not release.wait(timeout=5):
                    raise TimeoutError
                return "req"

        class TestAgent(DateAgent):
            request_type = Request

        agent = self.bind_tool(TestAgent).build()
        errors = []

        def receive():
            try:
                agent.receive(Request())
            except Exception as exc:
                errors.append(exc)

        with patch.object(agent.workflow, "run", return_value=None):
            thread = Thread(target=receive)
            thread.start()
            try:
                self.assertTrue(started.wait(timeout=5))
                with self.assertRaises(AgentLifecycleError):
                    agent.receive(DateRequest("2025-01", 1))
            finally:
                release.set()
                thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_invalid_workflow_does_not_publish_action_during_build(self):
        agent = self.bind_tool(DateAgent)
        bindings = agent.bindings
        with patch("datapilot_agent.core.base_agent.SingleActionWorkflow", return_value=object()):
            with self.assertRaises(AgentBindingError):
                agent.build()
        self.assertIs(agent.bindings, bindings)
        self.assertEqual(agent.lifecycle, AgentLifecycle.BOUND)
        self.assertEqual(agent.build().receive(DateRequest("2025-01", 1)).status, "success")
