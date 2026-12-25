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
        self.assertIsNone(json.loads(self.cli("stats"))["end_to_end_ms"]["p95"])
