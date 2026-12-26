from datetime import date, datetime, UTC
import unittest

from datapilot_agent.action.clarify_action import ClarifyAction
from datapilot_agent.action.payloads import ClarifyInput
from datapilot_agent.core.context import AgentContext
from datapilot_agent.memory.temporal import month_range, relative_month


class ResolverTest(unittest.TestCase):
    def setUp(self):
        self.context = AgentContext("c", "r", "mock")
        self.turn = 0
        self.confirmed = self.pending = None

    def ask(self, question, **kwargs):
        self.turn += 1
        output = ClarifyAction().run(self.context, ClarifyInput(
            question, confirmed=self.confirmed, pending=self.pending, turn=self.turn, **kwargs))
        if output.data:
            self.pending = output.data.pending
            if output.status == "success" and output.data.state:
                self.confirmed = output.data.state
        return output

    def test_followups(self):
        self.ask("2025年3月净销售额")
        self.assertEqual(self.ask("和上月比").data.baseline, "2025-02")
        self.ask("改成退款金额")
        state = self.ask("按百分比展示").data.state
        self.assertEqual((state.metric, state.unit, state.refund_basis), ("退款金额", "百分比", "下单日"))
        self.assertEqual((state.source("target").turn, state.source("metric").turn), (1, 3))
        self.assertEqual(state.source("baseline").original_kind, "derived")
        self.assertEqual(state.source("baseline").turn, 2)
        self.assertEqual(state.source("unit").kind, "explicit")
        self.assertIsNone(self.ask("不比较了").data.state.baseline)

    def test_partial(self):
        self.assertEqual(self.ask("3月净销售额下降多少").data.missing_fields, ("year", "baseline"))
        self.assertEqual(self.ask("2025年").data.missing_fields, ("baseline",))
        result = self.ask("上月").data
        self.assertEqual((result.target, result.baseline), ("2025-03", "2025-02"))
        self.assertEqual(self.ask("和去年同期比").data.baseline, "2024-03")
        self.assertIn("同期", self.ask("退款金额和去年相比怎么样").message)
        self.assertEqual(self.ask("取消").data.intent, "cancel")
        self.assertEqual(self.confirmed.metric, "净销售额")

    def test_explicit_pair(self):
        self.ask("净销售额下降了多少")
        self.assertEqual(self.ask("2025年4月和3月").data.missing_fields, ("unit",))
        result = self.ask("按百分比").data
        self.assertEqual((result.target, result.baseline), ("2025-04", "2025-03"))
        self.assertEqual(self.ask("改成2025年5月").data.baseline, "2025-03")

    def test_reference(self):
        local = relative_month(datetime(2025, 2, 28, 17, tzinfo=UTC), "Asia/Shanghai")
        self.assertEqual(local, month_range(2025, 3))
        self.assertEqual(month_range(2024, 2).end, date(2024, 3, 1))
        self.assertEqual(self.ask("上月净销售额", reference_date=date(2025, 1, 10)).data.state.target,
                         month_range(2024, 12))
        self.assertEqual(self.ask("2025年1月净销售额环比").data.baseline, "2024-12")

    def test_permission_and_new_topic(self):
        self.ask("2025年3月净销售额")
        self.assertEqual(self.ask("和上月比", allowed_columns={"orders": ("id", "day")}).status, "denied")
        self.ask("净销售额下降了多少")
        self.assertTrue(self.ask("2025年4月订单数").data.cancel_pending)
        self.assertFalse(self.confirmed.refund_basis)
        self.assertEqual(self.confirmed.storage_unit, "笔")
        self.assertEqual(self.ask("按元展示").status, "need_clarification")

    def test_partial_metric_and_year(self):
        self.assertIn("metric", self.ask("2025年4月").data.missing_fields)
        self.assertEqual(self.ask("订单数").data.resolved_question, "2025年4月订单数")
        self.assertEqual(self.ask("今年3月净销售额", reference_date=date(2026, 2, 1)).data.target, "2026-03")
        self.assertEqual(self.ask("和去年同期比").data.baseline, "2025-03")
        self.assertEqual(self.ask("那4月呢").data.baseline, "2025-04")
        self.assertFalse(self.ask("别比较了").data.baseline)
        self.assertEqual(self.ask("换成订单数").data.state.storage_unit, "笔")
        self.assertEqual(self.ask("那4月呢").data.resolved_question, "2026年4月订单数")

    def test_cancellation_and_annual_scope(self):
        self.ask("3月净销售额下降多少")
        self.assertEqual(self.ask("取消刚才的问题").data.intent, "cancel")
        self.ask("净销售额下降多少")
        self.assertEqual(self.ask("算了，查询2025年4月订单数").data.state.metric, "订单数")
        self.assertIn("去年全年", self.ask("退款金额和去年相比怎么样").message)
        self.assertEqual(self.ask("去年全年").status, "unsupported")

    def test_complex_question(self):
        original = "2025年3月净销售额，只看实付金额大于100元的订单"
        self.assertEqual(self.ask(original).data.resolved_question, original)
        self.assertEqual(self.ask("数量").data.resolved_question, "数量")
        self.assertEqual(self.ask("3月净销售额下降多少").status, "need_clarification")
        result = self.ask("2025年，和上月比").data
        self.assertEqual((result.target, result.baseline), ("2025-03", "2025-02"))

    def test_explicit_dimensions(self):
        for wording in ("按天", "按日"):
            first = self.ask(f"{wording}统计2025年3月订单数").data
            self.assertEqual(first.state.dimensions, ("日期",))
            second = self.ask("那4月呢").data
            self.assertEqual(second.resolved_question, "按日统计2025年4月订单数")
            self.assertEqual(second.state.source("dimensions").kind, "inherited")
            self.assertEqual(self.ask("换成退款金额").data.state.dimensions, ("日期",))
            self.assertEqual(self.ask("和上月比").status, "unsupported")
            self.assertEqual(self.ask("改成按月").data.resolved_question, "按月统计2025年4月退款金额")
            self.assertEqual(self.ask("和上月比").data.baseline, "2025-03")
            self.assertEqual(self.ask("别比较了").data.state.dimensions, ("月份",))
        self.assertEqual(self.ask("按日统计2025年4月比3月订单数").status, "unsupported")

    def test_pending_baseline_and_bare_month(self):
        self.ask("那4月呢")
        self.ask("2025年")
        self.assertEqual(self.ask("订单数").data.target, "2025-04")
        self.ask("换个话题，3月净销售额下降多少")
        self.ask("2025年")
        self.assertEqual(self.ask("2月").data.baseline, "2025-02")
        self.assertEqual(self.ask("和1月比").data.baseline, "2025-01")

    def test_fill_year_and_metric_together(self):
        question = self.ask("那4月呢").data
        self.assertEqual(question.missing_fields, ("confirmed_topic",))
        self.assertEqual(set(question.pending.missing_fields), {"year", "metric"})
        self.assertEqual(self.ask("2025年，订单数").data.resolved_question, "2025年4月订单数")

    def test_units_with_dimensions(self):
        for question, resolved in (("2025年3月按日统计净销售额，按元展示", "按日统计2025年3月净销售额"),
                                   ("按月统计2025年3月退款金额，按元展示", "按月统计2025年3月退款金额")):
            plan = self.ask(question).data
            self.assertEqual(plan.resolved_question, resolved + "，请返回整数分")
            self.assertEqual(plan.state.display_unit, "元")
