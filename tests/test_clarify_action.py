import unittest

from datapilot_agent.action.clarify_action import ClarifyAction
from datapilot_agent.action.payloads import ClarifyInput
from datapilot_agent.core.context import AgentContext
from datapilot_agent.memory.session_memory import MonthTopic


class ClarifyTests(unittest.TestCase):
    def resolve(self, text, pending=False):
        return ClarifyAction().run(AgentContext("c", "r", "test"), ClarifyInput(text, pending, None))

    def test_comparison_requires_pending_or_explicit_metric(self):
        output = self.resolve("净销售额变化了多少？")
        self.assertEqual(output.status, "need_clarification")
        self.assertTrue(output.data.pending_comparison)
        self.assertEqual(output.data.missing_fields, ("target", "baseline", "unit"))
        self.assertEqual(self.resolve("2025年4月比3月", True).data.missing_fields, ("unit",))
        self.assertEqual(self.resolve("金额", True).data.missing_fields, ("target", "baseline"))
        short = "2026年1月比2025年12月，按金额"
        self.assertFalse(self.resolve(short).data.target)
        plan = self.resolve(short, True).data
        self.assertEqual((plan.target, plan.baseline, plan.unit), ("2026-01", "2025-12", "金额"))
        self.assertFalse(plan.pending_comparison)

    def test_scope_and_extra_filters(self):
        self.assertEqual(self.resolve("用户表和商品分类").status, "denied")
        self.assertEqual(self.resolve("统计品类").status, "unsupported")
        self.assertFalse(self.resolve("按月统计2025年4月和3月的净销售额，仅限北京").data.target)

    def test_followup_needs_current_topic(self):
        missing = self.resolve("那4月呢")
        self.assertEqual(missing.status, "need_clarification")
        self.assertEqual(missing.data.missing_fields, ("confirmed_topic",))
        payload = ClarifyInput("那4月呢", False, MonthTopic("2025", "2025年3月订单数"))
        output = ClarifyAction().run(AgentContext("c", "r", "test"), payload)
        self.assertEqual(output.data.resolved_question, "2025年4月订单数")
