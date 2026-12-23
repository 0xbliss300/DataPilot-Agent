"""Tests for SQLite read-only isolation, write blocking, single-run counting, and empty tables."""

import importlib
import unittest
from sqlite3 import connect
from contextlib import closing

from tests.test_team import SessionCase
from datapilot_agent.resource.sqlite_db import SQLiteResource


class ResourceTest(SessionCase):
    def test_expanded_demo(self):
        from datapilot_agent.resource.sqlite_db import extend_demo
        extend_demo(self.path)
        extend_demo(self.path)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM orders").rows, ((144,),))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM refunds").rows, ((59,),))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM orders WHERE day='2024-02-29'").rows, ((1,),))

    def test_denial_preserves_orders(self):
        for sql in ("WITH x AS (SELECT 1) DELETE FROM orders", "SELECT 1; DELETE FROM orders",
                    "/* comment */ DELETE FROM orders", "SELECT * FROM sqlite_master"):
            with self.assertRaises(ValueError):
                self.session(sql).ask("查询")
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM orders").fetchone(), (3,))

    def test_cte_window_and_limits(self):
        sql = "WITH t AS (SELECT id FROM orders) SELECT row_number() OVER (ORDER BY id) FROM t"
        self.assertEqual(self.db.execute(sql).rows, ((1,), (2,), (3,)))
        with self.assertRaises(ValueError):
            SQLiteResource(self.path, max_rows=2).execute(sql)
        with self.assertRaises(ValueError):
            SQLiteResource(self.path, timeout_seconds=3)

    def test_empty_success(self):
        s = self.session("SELECT id FROM orders WHERE 0")
        self.assertIn("没有匹配记录", s.ask("查订单"))
        self.assertEqual((self.db.executions, s.last_state.llm_calls), (1, 1))
        self.assertEqual(s.last_state.stop_reason, "SUCCESS")


class TestResourceAndSQLImports(unittest.TestCase):
    def test_resource_and_sql_modules_importable(self) -> None:
        for mod in (
            "datapilot_agent.resource.base",
            "datapilot_agent.resource.sqlite_db",
            "datapilot_agent.resource.tool",
            "datapilot_agent.action.base",
            "datapilot_agent.action.sql_action",
            "datapilot_agent.action.clarify_action",
            "datapilot_agent.action.render_action",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))


if __name__ == "__main__":
    unittest.main()
