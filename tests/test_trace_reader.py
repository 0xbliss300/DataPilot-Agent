"""旧数据兼容、终态归类和 CLI 展示均使用临时日志。"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.trace import main
from datapilot_agent.tracer.reader import read_traces, statistics


class ReaderTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "trace.jsonl"
        events = [
            dict(trace_id="t1", span_id="b", parent_span_id="a", stage="sql.execute", elapsed_ms=2,
                 status="failed", error_code="UNKNOWN_COLUMN", sql="SELECT hidden", exception="hidden"),
            dict(trace_id="t1", span_id="a", stage="request", status="success", elapsed_ms=10,
                 tags=["hidden", "refund_fanout"], risk=.6, probe_calls=2),
            dict(trace_id="t2", span_id="a", stage="request", status="denied", elapsed_ms=20,
                 error_code="DENIED", stop_reason="DENIED", strategy="hidden"),
            dict(trace_id="t3", span_id="b", parent_span_id="a", stage="attempt"),
        ]
        lines = [json.dumps(row) for row in events]
        self.path.write_text("\n".join([*lines, lines[0], "[1]", "{"]), encoding="utf8")

    def cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            main([*args, "--file", str(self.path)])
        self.assertNotIn("hidden", buf.getvalue())
        return buf.getvalue()

    def test_cli_tree_and_limit(self):
        self.assertEqual(json.loads(self.cli("list", "--limit", "1"))["trace_id"], "t2")
        self.assertIn("DENIED", self.cli("show", "--last"))
        tree = self.cli("show", "t1")
        self.assertIn("\n  sql.execute ", tree)
        self.assertIn("refund_fanout", tree)
        self.assertEqual(tree, self.cli("show", "--trace-id", "t1"))

    def test_stats_and_errors(self):
        stats = json.loads(self.cli("stats"))
        self.assertEqual(stats["requests"], 2)
        self.assertEqual(stats["sql_calls"], 1)
        self.assertEqual(stats["probe_calls"], 2)
        self.assertIsNone(stats["queue_ms"]["mean"])
        self.assertEqual(stats["end_to_end_ms"], dict(samples=2, total=30, mean=15, p50=10, p95=20))
        self.assertEqual(stats, statistics([s for s, _ in read_traces([self.path, self.path])]))
        report = json.loads(self.cli("errors"))
        self.assertEqual(report["traces_by_error_code"]["terminal"]["DENIED"], 1)
        outcomes = [row["outcome"] for row in report["traces"]]
        self.assertEqual(outcomes, ["terminal", "recovered"])

    def test_disconnected_and_null(self):
        rows = [dict(trace_id="t", span_id="a", stage="request", status="success"),
                dict(trace_id="t", span_id="b", parent_span_id="b", stage="llm.generate"),
                dict(trace_id="u", span_id="c", stage="request", status=None)]
        self.path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
        self.assertEqual(read_traces([self.path]), [])

    def test_empty(self):
        self.path.write_bytes(b"\xff")
        self.assertEqual(self.cli("list"), "")
        self.assertIn("暂无可展示的追踪记录", self.cli("list", "--format", "text"))
        self.assertIsNone(json.loads(self.cli("stats"))["end_to_end_ms"]["p95"])

    def test_list_text_and_conv_id_filter(self):
        events = [
            dict(trace_id="tc1", span_id="r", conv_id="conv-a", stage="request", schema_version="2",
                 status="success", ended_at="2026-12-25T10:00:00Z", elapsed_ms=12, sql="SELECT secret"),
            dict(trace_id="tc2", span_id="r", conv_id="conv-a", stage="request", schema_version="2",
                 status="failed", ended_at="2026-12-25T10:01:00Z", elapsed_ms=25, error_code="TIMEOUT"),
            dict(trace_id="tc3", span_id="r", conv_id="conv-b", stage="request", schema_version="2",
                 status="success", ended_at="2026-12-25T10:02:00Z", elapsed_ms=8),
        ]
        self.path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf8")

        table = self.cli("list", "--format", "text")
        for header in ("Trace ID", "Status", "ModelCalls", "SQL", "Probe", "Tokens", "Time"):
            self.assertIn(header, table)
        self.assertIn("tc1", table)
        self.assertIn("tc2", table)
        self.assertIn("tc3", table)
        self.assertNotIn("SELECT", table)

        # --conv-id 过滤，支持与 --limit 组合
        filtered_json = self.cli("list", "--conv-id", "conv-a").strip().splitlines()
        self.assertEqual([json.loads(line)["trace_id"] for line in filtered_json], ["tc2", "tc1"])
        filtered_limited = self.cli("list", "--conv-id", "conv-a", "--limit", "1").strip().splitlines()
        self.assertEqual([json.loads(line)["trace_id"] for line in filtered_limited], ["tc2"])

        filtered_text = self.cli("--format", "text", "list", "--conv-id", "conv-b")
        self.assertIn("tc3", filtered_text)
        self.assertNotIn("tc1", filtered_text)
        self.assertNotIn("tc2", filtered_text)

    def test_show_text_tree_verification_and_redaction(self):
        events = [
            dict(trace_id="tv1", span_id="root", conv_id="conv-v", stage="request", schema_version="2",
                 status="success", stop_reason="SUCCESS", strategy="I", ended_at="2026-12-25T12:00:00Z",
                 elapsed_ms=120, self_ms=10, queue_ms=5, api_key="sk-secret-hidden", sql="SELECT hidden"),
            dict(trace_id="tv1", span_id="p1", parent_span_id="root", stage="policy.decide",
                 start_offset_ms=5, elapsed_ms=1, strategy="I", triggered=True, selected=True,
                 risk=0.75, risk_threshold=0.5, tags=["refund_fanout", "hidden_tag"]),
            dict(trace_id="tv1", span_id="m1", parent_span_id="root", stage="llm.generate",
                 start_offset_ms=10, elapsed_ms=40, attempt=1, candidate_id="r1#a1",
                 input_tokens=100, output_tokens=20, stage_timeout_ms=60000,
                 budget_remaining_before_ms=110000, budget_remaining_after_ms=70000),
            dict(trace_id="tv1", span_id="pr1", parent_span_id="root", stage="probe.execute",
                 start_offset_ms=50, elapsed_ms=8, snapshot="A", snapshot_index=1,
                 status="success"),
            dict(trace_id="tv1", span_id="vd1", parent_span_id="root", stage="verify.decision",
                 start_offset_ms=58, elapsed_ms=2, verdict="revise", counterexample=True,
                 completed=True),
            dict(trace_id="tv1", span_id="m2", parent_span_id="root", stage="llm.generate",
                 start_offset_ms=65, elapsed_ms=35, attempt=2, candidate_id="r1#a2",
                 previous_candidate_id="r1#a1", input_tokens=110, output_tokens=25,
                 revised_unverified=True),
        ]
        self.path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf8")

        # 两种 --format text 位置均需可用且输出一致
        report_after = self.cli("show", "--trace-id", "tv1", "--format", "text")
        report_before = self.cli("--format", "text", "show", "--last")
        self.assertEqual(report_after, report_before)

        for expected in (
            "DataPilot-Agent Trace",
            "Trace ID", "tv1",
            "Conv ID", "conv-v",
            "Strategy", "I",
            "Execution Tree",
            "├── ", "└── ",
            "Verification",
            "Risk Score", "0.75",
            "Risk Tags", "refund_fanout",
            "Verdict", "revise",
            "Revised SQL", "Yes",
            "Reverification", "Not performed",
        ):
            self.assertIn(expected, report_after)
        self.assertNotIn("SELECT", report_after)
        self.assertNotIn("sk-secret", report_after)
        self.assertNotIn("hidden", report_after)

        # JSON 模式 format_tree 亦保留新补充字段
        json_out = self.cli("show", "--trace-id", "tv1")
        for key in ("stage_timeout_ms", "budget_remaining_before_ms", "budget_remaining_after_ms",
                    "queue_ms", "snapshot", "selected", "risk_threshold"):
            self.assertIn(f"{key}=", json_out)

    def test_stats_and_errors_text(self):
        stats_text = self.cli("stats", "--format", "text")
        for expected in ("DataPilot-Agent Trace Stats", "Requests", "Average=", "P50=", "P95=",
                         "Model=", "SQL=", "Probe=", "Cache=", "Tokens", "Verification", "Triggered="):
            self.assertIn(expected, stats_text)

        errors_text = self.cli("errors", "--format", "text")
        for expected in ("DataPilot-Agent Error Report", "[terminal]", "DENIED", "[recovered]", "UNKNOWN_COLUMN"):
            self.assertIn(expected, errors_text)
        self.assertNotIn("SELECT", errors_text)

    def test_show_text_deduplicates_risk_score(self):
        events = [
            dict(trace_id="tr1", span_id="root", stage="request", schema_version="2",
                 status="success", stop_reason="SUCCESS", strategy="I", elapsed_ms=50),
            dict(trace_id="tr1", span_id="rs", parent_span_id="root", stage="risk.score",
                 start_offset_ms=5, elapsed_ms=1, risk=0.6, tags=["refund_fanout"]),
            dict(trace_id="tr1", span_id="v", parent_span_id="root", stage="verify",
                 start_offset_ms=10, elapsed_ms=20, risk=0.6, verdict="pass"),
            dict(trace_id="tr1", span_id="vd", parent_span_id="v", stage="verify.decision",
                 start_offset_ms=25, elapsed_ms=1, risk=0.6, verdict="pass", completed=True),
        ]
        self.path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf8")
        report = self.cli("show", "--trace-id", "tr1", "--format", "text")
        self.assertIn("Risk Score     : 0.6\n", report)
        self.assertNotIn("0.6, 0.6", report)
