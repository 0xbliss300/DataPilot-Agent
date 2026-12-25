"""追踪快照、时间口径和脱敏回归。"""
import unittest
from dataclasses import FrozenInstanceError

from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.tracer import (
    ErrorCategory,
    SkipReason,
    SpanRecord,
    TraceStage,
    TraceStatus,
    TraceSummary,
    Tracer,
    Verdict,
)
from datapilot_agent.tracer.status import CATEGORIES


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

    def test_enums_and_record_properties(self):
        self.assertEqual(TraceStatus.SUCCESS, "success")
        self.assertEqual(TraceStage.PROBE_EXECUTE, "probe.execute")
        self.assertEqual(ErrorCategory.NETWORK, "NETWORK")
        self.assertEqual(Verdict.REVISE, "revise")
        self.assertEqual(SkipReason.ALREADY_VERIFIED, "ALREADY_VERIFIED")
        self.assertEqual(CATEGORIES["HTTP_ERROR"], "NETWORK")
        self.assertEqual(CATEGORIES["CONNECTION_ERROR"], "NETWORK")
        self.assertIn("root_request_id", TraceSummary.__annotations__)

        tracer = Tracer(source="local", clock=lambda: 5.0)
        with tracer.span(
            "req-1", TraceStage.LLM_GENERATE,
            conv_id="conv-1", parent_request_id="parent-1",
            agent="SQLAnalystAgent", provider="local",
            model_version="local/test-v1", prompt_version="sql-v1",
            started_at=1.0, ended_at=3.0,
            stage_timeout=2.5, model_verified=True,
            input_tokens=10, output_tokens=5,
            selected=True, snapshot="A",
            status=TraceStatus.SUCCESS, reason=SkipReason.DISABLED, verdict=Verdict.PASS,
        ) as event:
            event["error_code"] = "HTTP_ERROR"
        rec = tracer.records[-1]
        self.assertIsInstance(rec, SpanRecord)
        self.assertEqual(rec.stage, "llm.generate")
        self.assertIs(type(rec.stage), str)
        self.assertEqual(rec.status, "success")
        self.assertIs(type(rec.status), str)
        self.assertEqual(rec.conv_id, "conv-1")
        self.assertEqual(rec.request_id, "req-1")
        self.assertEqual(rec.root_request_id, "req-1")
        self.assertEqual(rec.parent_request_id, "parent-1")
        self.assertEqual(rec.agent, "SQLAnalystAgent")
        self.assertTrue(rec.started_at.endswith("Z"))
        self.assertTrue(rec.ended_at.endswith("Z"))
        self.assertEqual(rec.start_offset_ms, 0)
        self.assertEqual(rec.end_offset_ms, 2000)
        self.assertEqual(rec.provider, "local")
        self.assertEqual(rec.model_version, "local/test-v1")
        self.assertEqual(rec.prompt_version, "sql-v1")
        self.assertIs(rec.model_verified, True)
        self.assertEqual(rec.input_tokens, 10)
        self.assertEqual(rec.output_tokens, 5)
        self.assertEqual(rec.error_code, "HTTP_ERROR")
        self.assertEqual(rec.error_category, "NETWORK")
        flat = rec.to_dict()
        self.assertEqual(flat["reason"], "DISABLED")
        self.assertIs(type(flat["reason"]), str)
        self.assertEqual(flat["verdict"], "pass")
        self.assertIs(type(flat["verdict"]), str)
        self.assertEqual(flat["stage_timeout_ms"], 2500)
        self.assertIs(flat["selected"], True)
        self.assertEqual(flat["snapshot"], "A")
        with self.assertRaises((AttributeError, TypeError)):
            rec.conv_id = "other"

    def test_snapshot_enum_and_stage_timeout_ms(self):
        tracer = Tracer()
        with tracer.span("r", "probe.execute", snapshot="invalid", stage_timeout=1.25):
            pass
        row = tracer.spans[-1]
        self.assertNotIn("snapshot", row)
        self.assertEqual(row["stage_timeout_ms"], 1250)
