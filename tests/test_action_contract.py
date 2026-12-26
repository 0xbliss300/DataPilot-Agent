"""动作结果兼容与约束。"""
from dataclasses import FrozenInstanceError
import unittest

from datapilot_agent.action.base import ActionOutput, ActionStatus, QueryResult
from datapilot_agent.action.payloads import SQLInput
from datapilot_agent.action.results import ReviewDecision
from datapilot_agent.verification.risk import Risk


class ContractTest(unittest.TestCase):
    def test_legacy_and_factories(self):
        rows = QueryResult(("金额分",), (), 0)
        self.assertEqual(ActionOutput("success", rows), ActionOutput.success(rows))
        self.assertIs(ActionOutput("success", rows).status, ActionStatus.SUCCESS)
        decision = ReviewDecision("error", Risk(0, ()))
        self.assertEqual(ActionOutput("failed", decision, "PROBE_ERROR"),
                         ActionOutput.failure("PROBE_ERROR", data=decision))
        self.assertEqual(ActionOutput.denied("拒绝").status, "denied")
        self.assertEqual(ActionOutput.need_clarification("哪个月？").status, "need_clarification")
        self.assertEqual(ActionOutput.unsupported("缺字段").status, "unsupported")
        with self.assertRaises(FrozenInstanceError):
            SQLInput("SELECT 1", "c").sql = "SELECT 2"

    def test_invalid_combinations(self):
        with self.assertRaises(ValueError):
            ReviewDecision("success", Risk(0, ()))
        with self.assertRaises(ValueError):
            SQLInput("SELECT 1", "c", "unknown")
        for args in [("unknown",), ("success",), ("success", 1, "ERROR"), ("failed",),
                     ("denied", 1, "DENIED"), ("unsupported", None, "X", "", True),
                     ("failed", None, " ", "", False), ("success", 1, None, "", False, ("",))]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                ActionOutput(*args)
