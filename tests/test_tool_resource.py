"""工具拒绝路径必须在调用处理函数前结束。"""
from unittest import TestCase
from unittest.mock import Mock
from datapilot_agent.action import ActionExecutor, ToolAction, ToolInput, ToolResult
from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import MiddlewarePipeline, BudgetGuardMiddleware
from datapilot_agent.core.state import RunState
from datapilot_agent.resource import ResourcePolicy
from datapilot_agent.resource.errors import ResourceDenied, ResourceAlreadyRegistered
from datapilot_agent.resource.tool import (ToolResource, ToolSpec, MonthOffsetInput,
                                             MonthOffsetResult, month_offset, date_tools)
from datapilot_agent.tracer.tracer import Tracer


class ToolTests(TestCase):
    def setUp(self):
        self.ctx = AgentContext("conv", "req", "test")
        self.state = RunState()
        self.handler = Mock(side_effect=month_offset)
        self.tools = ToolResource(ResourcePolicy(allowed_tools={"month_offset"}))
        for name in ("month_offset", "forbidden"):
            self.tools.register(ToolSpec(name, "月份", MonthOffsetInput, MonthOffsetResult, self.handler))
        self.tools.freeze()
        self.pipeline = MiddlewarePipeline.with_defaults(max_tool_calls=12)
        self.executor = ActionExecutor(self.pipeline)
        self.tracer = Tracer()
        self.action = ToolAction(self.tools, state=self.state,
                                 span=lambda stage, **kw: self.tracer.span("req", stage, **kw))
        self.executor.register(self.action, ToolInput, ToolResult)
        self.args = dict(month="2025-01", offset=-1)

    def invoke(self, name="month_offset", **kwargs):
        return self.executor.execute(self.ctx, self.action, ToolInput(name, {**self.args, **kwargs}))

    def test_cross_year_and_budget(self):
        self.assertEqual(self.invoke().data.value.month, "2024-12")
        self.assertEqual(self.invoke(month="2025-12", offset=1).data.value.month, "2026-01")
        self.assertEqual(self.handler.call_count, 2)
        self.assertEqual(self.pipeline.get(BudgetGuardMiddleware).tool_calls, 2)
        self.assertEqual(self.state.resource_stats["date_tools"].successes, 2)

    def test_unknown_unauthorized_invalid(self):
        for name in ("unknown", "forbidden"):
            self.assertEqual(self.invoke(name).error_code, "TOOL_NOT_ALLOWED")
        for kwargs in ({"offset": True}, {"offset": 1.5}, {"offset": -1201}, {"month": "2025-13"},
                       {"month": "0001-01"}, {"extra": "sensitive_value"}):
            self.assertEqual(self.invoke(**kwargs).error_code, "INVALID_INPUT")
        self.assertEqual(self.executor.execute(self.ctx, self.action, ToolInput("month_offset", {})).status,
                         "denied")
        self.handler.assert_not_called()
        self.assertEqual(self.state.resource_stats["date_tools"].precheck_denied, 9)
        self.assertNotIn("sensitive_value", str(self.tracer.spans))

    def test_wrong_output_and_error_redaction(self):
        for outcome in (lambda p: "bad", ValueError("sensitive_value")):
            self.handler.side_effect = outcome
            result = self.invoke()
            self.assertEqual(result.error_code, "TOOL_ERROR")
            self.assertNotIn("sensitive_value", str(result))
        self.assertEqual(self.state.resource_stats["date_tools"].errors, 2)

    def test_expired_budget(self):
        ctx = AgentContext("conv", "req", "test", budget=TimeBudget(0, 1))
        with self.assertRaises(TimeoutError):
            self.tools.invoke("month_offset", self.args, ctx, clock=lambda: 1)
        self.handler.assert_not_called()

    def test_describe_freeze_duplicate(self):
        self.assertEqual(self.tools.list_tools(), ("month_offset",))
        self.assertEqual(self.tools.describe("month_offset")["parameters"]["offset"], "int")
        spec = ToolSpec("x", "月份", MonthOffsetInput, MonthOffsetResult, self.handler)
        with self.assertRaises(ResourceDenied):
            date_tools().register(spec)
        tools = ToolResource(ResourcePolicy())
        tools.register(spec)
        with self.assertRaises(ResourceAlreadyRegistered):
            tools.register(spec)
