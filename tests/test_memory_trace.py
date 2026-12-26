"""记忆追踪只记录来源类别与字段名。"""
import json

from datapilot_agent.llm.mock_client import QUERY_B
from datapilot_agent.tracer.records import sanitize_span
from tests.test_team import SessionCase


class MemoryTraceTests(SessionCase):
    def test_safe_fields_and_counts(self):
        session = self.session(QUERY_B, "SELECT 0")
        session.ask("2025年3月净销售额")
        session.ask("和上月比")
        rows = [r for r in session.tracer.spans if r["stage"].startswith("memory.")]
        stages = [r["stage"] for r in rows]
        for stage in ("memory.resolve", "memory.merge", "memory.commit", "memory.release"):
            self.assertEqual(stages.count(stage), 2)
        merge = [r for r in rows if r["stage"] == "memory.merge"][-1]
        self.assertIn("metric", merge["inherited_fields"])
        self.assertIn("baseline", merge["derived_fields"])
        raw = json.dumps(rows, ensure_ascii=False)
        for text in ("净销售额", "2025-03", "13500", "SELECT", "和上月比"):
            self.assertNotIn(text, raw)
        self.assertEqual(session.last_state.sql_executions, 2)
        self.assertEqual(sanitize_span({"missing_fields": ["metric", "SELECT", "2025-03"]}),
                         {"missing_fields": ["metric"]})

    def test_cancel_pending_and_failed_release(self):
        session = self.session("DELETE FROM orders")
        session.ask("净销售额下降多少？")
        session.ask("取消")
        with self.assertRaises(ValueError):
            session.ask("订单数")
        stages = [r["stage"] for r in session.tracer.spans]
        self.assertIn("memory.pending", stages)
        self.assertIn("memory.cancel", stages)
        self.assertNotIn("memory.commit", stages)
        self.assertEqual(stages.count("memory.release"), 3)
        self.assertFalse(session.memory.pending_comparison)
