"""通过不含数据库的日期工具验证装配、隔离和预算。"""
import unittest
from unittest.mock import patch

from datapilot_agent.action.tool_action import ToolAction, ToolInput
from datapilot_agent.agents.date_agent import DateAgent, DateRequest
from datapilot_agent.core.agent_types import AgentLifecycle
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.errors import AgentBindingError, AgentLifecycleError
from datapilot_agent.core.middleware import PermissionGuardMiddleware, TracingMiddleware
from datapilot_agent.memory import AgentMemory
from datapilot_agent.resource.tool import date_tools
from datapilot_agent.tracer.tracer import Tracer


class DateTests(unittest.TestCase):
    def setUp(self):
        self.ctx = AgentContext("conv", "req", "mock", agent_name="date")
        self.memory = AgentMemory()
        self.tracer = Tracer()
        self.action = ToolAction(date_tools())
        self.req = DateRequest("2025-01", -1)

    def bind(self, *hooks):
        return DateAgent().bind(self.ctx, self.memory, None, self.action,
                                TracingMiddleware(self.tracer), *hooks)

    def test_build(self):
        agent = DateAgent()
        with self.assertRaises(AgentLifecycleError):
            agent.build()
        with self.assertRaises(AgentLifecycleError):
            agent.receive(self.req)
        with self.assertRaises(AgentBindingError):
            agent.bind(self.ctx, self.memory).build()
        agent = self.bind()
        self.assertEqual(agent.lifecycle, AgentLifecycle.BOUND)
        self.assertIs(agent.build(), agent)
        workflow = agent.workflow
        self.assertIs(agent.build().workflow, workflow)
        with self.assertRaises(AgentLifecycleError):
            agent.bind(self.ctx, self.memory, None, self.action)
        with self.assertRaises(TypeError):
            agent.receive(ToolInput("other", {}))
        self.assertEqual(agent.lifecycle, AgentLifecycle.BUILT)

    def test_date(self):
        agent = self.bind().build()
        with patch.object(self.action.resource, "invoke", wraps=self.action.resource.invoke) as invoke:
            result = agent.send(agent, self.req)
            invoke.assert_called_once()
        self.assertEqual(result.data.value.month, "2024-12")
        self.assertFalse(self.memory.history)
        roots = [s for s in self.tracer.spans if s["parent_span_id"] is None]
        self.assertEqual(len(roots), 1)
        self.assertEqual([roots[0][k] for k in ("llm_calls", "sql_calls", "probe_calls", "tool_calls")],
                         [0, 0, 0, 1])
        self.assertNotIn("2025-01", str(self.tracer.spans))
        self.assertEqual(agent.state.resource_stats["date_tools"].handler_calls, 1)

    def test_unlimited_guard_still_counts_tools(self):
        from datapilot_agent.core.middleware import BudgetGuardMiddleware

        agent = self.bind(BudgetGuardMiddleware()).build()
        self.assertEqual(agent.receive(self.req).status, "success")
        self.assertEqual(self.tracer.spans[-1]["tool_calls"], 1)

    def test_denial_and_expiry(self):
        with patch.object(self.action.resource, "invoke") as invoke:
            blocked = self.bind(PermissionGuardMiddleware(allowed_actions=())).build()
            self.assertEqual(blocked.receive(self.req).status, "denied")
            expired = DateAgent().bind(AgentContext("c", "r", "mock", deadline=1),
                                       self.memory, action=self.action, clock=lambda: 2).build()
            with self.assertRaises(TimeoutError):
                expired.receive(self.req)
            invoke.assert_not_called()
        self.assertEqual(self.bind().build().receive(DateRequest("2025-13", 0)).status, "denied")

    def test_shared_template_isolation(self):
        first = self.bind().build()
        second = DateAgent().bind(AgentContext("other", "second", "mock"), AgentMemory(),
                                  action=self.action).build()
        first.receive(self.req)
        second.receive(DateRequest("2025-12", 1))
        self.assertIsNot(first.action, second.action)
        self.assertIsNone(self.action.state)
        self.assertIsNot(first.state, second.state)
        self.assertEqual(first.state.resource_stats["date_tools"].handler_calls, 1)
        self.assertEqual(second.state.resource_stats["date_tools"].handler_calls, 1)

    def test_generic_layer_imports(self):
        import ast
        import inspect
        from datapilot_agent.core import base_agent, agent_runtime, agent_types, workflow
        for module in (base_agent, agent_types, agent_runtime, workflow):
            tree = ast.parse(inspect.getsource(module))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn((node.module or "").split(".")[-1],
                                     {"team", "sql_action", "sql_analyst", "contracts", "sqlite_db", "probe"})
                if isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "sql")

    def test_date_agent_cannot_invoke_other_authorized_tool(self):
        from datapilot_agent.resource.policy import ResourcePolicy
        from datapilot_agent.resource.tool import (
            MonthOffsetInput, MonthOffsetResult, ToolResource, ToolSpec, month_offset,
        )
        tools = ToolResource(ResourcePolicy(allowed_tools={"other"}))
        tools.register(ToolSpec("other", "其他工具", MonthOffsetInput, MonthOffsetResult, month_offset))
        tools.freeze()
        agent = DateAgent().bind(self.ctx, self.memory, action=ToolAction(tools)).build()
        with patch.object(tools, "invoke", wraps=tools.invoke) as invoke:
            self.assertEqual(agent.receive(self.req).status, "denied")
            self.assertEqual(invoke.call_args.args[0], "month_offset")
        self.assertEqual(agent.state.resource_stats["date_tools"].handler_calls, 0)
