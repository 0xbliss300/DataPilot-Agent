import json

from tests.test_team import SessionCase


class TraceTest(SessionCase):
    def test_nested_retry(self):
        s = self.session("SELECT missing", "SELECT 42")
        s.ask("秘密问题")
        spans = s.tracer.spans
        root = spans[-1]
        self.assertIsNone(root["parent_span_id"])
        self.assertEqual(root["stage"], "request")
        self.assertEqual(root["status"], "success")
        self.assertEqual(len({r["trace_id"] for r in spans}), 1)
        attempts = [r for r in spans if r["stage"] == "attempt"]
        self.assertEqual([r["status"] for r in attempts], ["retry", "success"])
        calls = [r for r in spans if r["stage"] == "llm.generate"]
        self.assertEqual([r["parent_span_id"] for r in calls], [a["span_id"] for a in attempts])
        path = self.path.with_suffix(".jsonl")
        s.tracer.export(path)
        s.tracer.export(path)
        raw = path.read_text(encoding="utf8")
        self.assertEqual(len(raw.splitlines()), len(spans))
        for secret in ("秘密问题", "SELECT", "missing"):
            self.assertNotIn(secret, raw)

    def test_rejected_and_cached(self):
        s = self.session("DELETE FROM orders")
        with self.assertRaises(ValueError):
            s.ask("拒绝")
        self.assertEqual(s.tracer.spans[-1]["status"], "denied")
        self.assertEqual(self.db.executions, 0)
        s = self.session("SELECT missing", "SELECT missing")
        with self.assertRaises(RuntimeError):
            s.ask("失败")
        self.assertEqual(sum(r["stage"] == "sql.execute" for r in s.tracer.spans), 1)
        self.assertTrue(any(r.get("cache_hit") for r in s.tracer.spans))
        self.assertFalse(s.tracer.spans[-1]["ok"])
