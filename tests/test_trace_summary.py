"""只按实际调用计数，缺失 usage 与显式零分开。"""
import unittest

from datapilot_agent.tracer.summary import build_summary


def sample(*children, **root):
    rows = [dict(parent_span_id="root", elapsed_ms=2, **event) for event in children]
    return build_summary([*rows, dict(stage="request", span_id="root", status="success",
                                      elapsed_ms=30, **root)])


class SummaryTest(unittest.TestCase):
    def test_usage_and_calls(self):
        result = sample(
            dict(stage="main.generate", input_tokens=0, output_tokens=0),
            dict(stage="planner.replan", input_tokens=5, output_tokens=4),
            dict(stage="llm.generate", input_tokens=3),
            dict(stage="llm.generate", executed=False),
            dict(stage="sql.execute"), dict(stage="sql.cache"), dict(stage="probe.execute"),
            dict(stage="sql.request", llm_calls=10, sql_calls=10),
            main_calls=2, probe_calls=10,
        )
        self.assertEqual([result[f"{key}_model_calls"] for key in ("total", "main", "replan", "sql")],
                         [3, 1, 1, 1])
        self.assertEqual(result["usage_reported_calls"], 2)
        self.assertFalse(result["token_usage_complete"])
        self.assertEqual((result["known_input_tokens"], result["known_output_tokens"]), (8, 4))
        self.assertIsNone(result["total_tokens"])
        self.assertEqual([result[k] for k in ("sql_calls", "probe_calls", "cache_hits")], [1, 1, 1])
        self.assertEqual(result["model_elapsed_ms"], 6)
        self.assertEqual(result["end_to_end_ms"], 30)

    def test_zero_and_complete(self):
        self.assertEqual(sample()["total_tokens"], 0)
        self.assertEqual(sample(dict(stage="llm.generate", input_tokens=4, output_tokens=0))["total_tokens"], 4)

    def test_review_and_retry(self):
        result = sample(
            dict(stage="policy.decide", triggered=True),
            dict(stage="verify.decision", completed=True, counterexample=True, verdict="revise"),
            dict(stage="verify", verdict="revise"), dict(stage="attempt", status="retry"),
            dict(stage="llm.generate", attempt=2),
            dict(stage="sql.request", warning=True, revised_unverified=True, strategy="I"),
        )
        self.assertEqual(result["strategy"], "I")
        self.assertEqual(result["verification_completed_count"], 1)
        self.assertEqual(result["counterexample_count"], 1)
        self.assertEqual(result["retry_count"], 1)
        for key in ("revision_triggered", "verification_triggered", "revised_unverified", "warning"):
            self.assertTrue(result[key])

    def test_sql_error_retry_sets_revision_triggered(self):
        result = sample(
            dict(stage="sql.execute", attempt=1, status="failed", error_code="UNKNOWN_COLUMN"),
            dict(stage="attempt", status="retry", error_code="UNKNOWN_COLUMN"),
            dict(stage="llm.generate", attempt=2, input_tokens=5, output_tokens=3),
            dict(stage="sql.execute", attempt=2, status="success"),
        )
        self.assertEqual(result["retry_count"], 1)
        self.assertTrue(result["revision_triggered"])
        self.assertEqual(result["counterexample_count"], 0)
