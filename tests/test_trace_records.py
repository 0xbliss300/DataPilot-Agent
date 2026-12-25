"""追踪快照、时间口径和脱敏回归。"""
import unittest
from dataclasses import FrozenInstanceError

from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.tracer import Tracer


class RecordTest(unittest.TestCase):
    def test_intervals_and_budget(self):
        tracer = Tracer(clock=lambda: 10)
        with tracer.span("r", "request", budget=TimeBudget(0, 9), started_at=0):
            for start, end in [(1, 5), (3, 7), (8, 9)]:
                with tracer.span("r", "attempt", started_at=start, ended_at=end):
                    pass
            tracer.release()
        self.assertEqual(len(tracer.spans), 4)
        root = tracer.spans[-1]
        self.assertEqual(root["self_ms"], 3000)
        self.assertEqual(root["budget_total_ms"], 9000)
        self.assertEqual(root["budget_remaining_before_ms"], 9000)
        self.assertEqual(root["budget_remaining_after_ms"], 0)
        self.assertTrue(root["started_at"].endswith("Z"))
        self.assertEqual(root["schema_version"], "2")

    def test_mutation_and_sanitization(self):
        tracer = Tracer()
        with tracer.span("r", "request") as event:
            event.update(trace_id="secret", status=[], tags=["refund_fanout", "secret"],
                         agent={"secret": True}, elapsed_ms="secret", input_tokens=True,
                         error_code="secret", model_version="sk-test123", question="secret")
            with tracer.span("r", "attempt"):
                pass
        event["tags"].clear()
        spans = tracer.spans
        self.assertEqual(spans[0]["trace_id"], spans[1]["trace_id"])
        self.assertNotIn("secret", str(spans))
        self.assertNotIn("sk-test", str(spans))
        self.assertEqual(spans[-1]["tags"], ["refund_fanout"])
        spans[-1]["tags"].clear()
        self.assertTrue(tracer.spans[-1]["tags"])
        with self.assertRaises(FrozenInstanceError):
            tracer.records[-1].stage = "other"

    def test_enum_and_metadata_boundaries(self):
        tracer = Tracer()
        with tracer.span("r", "request", model_version="Qwen/Qwen3.5-8B") as event:
            event.update(reason="UNSUPPORTED_SCHEMA", warning=True, warning_codes=["raw"],
                         agent="raw", provider="raw", status="success", verdict="error",
                         probe_calls=-1, output_tokens=float("inf"))
        root = tracer.spans[-1]
        self.assertEqual(root["model_version"], "Qwen/Qwen3.5-8B")
        self.assertEqual(root["reason"], "UNSUPPORTED_SCHEMA")
        self.assertEqual(root["warning_codes"], ["PROBE_ERROR"])
        self.assertEqual(root["status"], "success")
        self.assertEqual(root["verdict"], "error")
        self.assertNotIn("raw", str(root))
        self.assertNotIn("probe_calls", root)
        self.assertNotIn("output_tokens", root)

    def test_error_classification(self):
        tracer = Tracer()
        with self.assertRaises(TimeoutError), tracer.span("r", "request"):
            raise TimeoutError("secret")
        self.assertEqual(tracer.spans[-1]["error_category"], "TIMEOUT")
        self.assertNotIn("secret", str(tracer.spans))
