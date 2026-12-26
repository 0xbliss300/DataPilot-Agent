import unittest
from decimal import Decimal

from datapilot_agent.action.monthly_action import MonthlyAction, reference_sql
from datapilot_agent.action.payloads import MonthlyInput
from datapilot_agent.action.results import QueryResult
from datapilot_agent.core.context import AgentContext


class MonthlyTests(unittest.TestCase):
    def compare(self, rows, model=None, unit="百分比"):
        reference = QueryResult(("月份", "净销售额分"), rows, 0)
        candidate = None if model is None else QueryResult(("m", "v"), model, 1)
        payload = MonthlyInput("2025-04", "2025-03", unit, candidate, reference)
        return MonthlyAction().run(AgentContext("c", "r", "test"), payload).data

    def test_exact_integer_multiset(self):
        rows = (("2025-03", 200), ("2025-04", 100))
        match = self.compare(rows, rows[::-1])
        self.assertEqual(match.source, "model")
        self.assertEqual(match.result.columns, ("月份", "净销售额分"))
        self.assertIn("-50.00%", match.summary)
        self.assertEqual(match.delta_cents, -100)
        self.assertEqual(match.change_rate, Decimal("-0.5"))
        for candidate in (None, rows + rows, (rows[0], ("2025-04", 100.0)), ((),)):
            result = self.compare(rows, candidate, "金额")
            self.assertEqual(result.source, "fallback")
            self.assertIn("-100 分", result.summary)

    def test_missing_and_nonpositive(self):
        self.assertIn("缺少月份", self.compare(()).summary)
        for base in (0, -1):
            result = self.compare((("2025-03", base), ("2025-04", 10)))
            self.assertIn("非正", result.summary)
            self.assertIsNone(result.change_rate)
            self.assertEqual(result.delta_cents, 10 - base)

    def test_reference_month_validation(self):
        for target in ("0000-01", "2025-13", "2025-03", "2025-04' OR 1=1"):
            with self.assertRaises(ValueError):
                reference_sql(target, "2025-03", "月度")
