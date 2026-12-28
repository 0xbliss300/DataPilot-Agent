from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from datapilot_agent.llm.contracts import GenerateSQLResponse
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize


# 需要继承业务条件的回放必须真正查询对应月份，常量无法证明查询范围。
FEB_COUNT = "SELECT COUNT(*) FROM orders WHERE day >= '2025-02-01' AND day < '2025-03-01'"
MAR_COUNT = "SELECT COUNT(*) FROM orders WHERE day >= '2025-03-01' AND day < '2025-04-01'"
APR_COUNT = "SELECT COUNT(*) FROM orders WHERE day >= '2025-04-01' AND day < '2025-05-01'"


class ScriptedClient:
    provider, model = "openai", "test"

    def __init__(self, *queries):
        self.requests = []
        self.queries = iter(queries)

    def generate(self, request):
        self.requests.append(request)
        return GenerateSQLResponse(request.request_id, self.model, next(self.queries),
                                   source=self.provider)


class SessionCase(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "demo.db"
        initialize(self.path)
        self.db = SQLiteResource(self.path)

    def session(self, *queries, budget=2):
        return ChatSession(ScriptedClient(*queries), self.db, max_attempts=budget)


class TeamTest(SessionCase):
    def test_budget(self):
        for n in (1, 2, 3):
            with self.subTest(n=n):
                session = self.session("SELECT missing", "SELECT missing2", "SELECT 3", budget=n)
                if n == 3:
                    self.assertIn("| 3 |", session.ask("订单数"))
                else:
                    with self.assertRaises(ValueError):
                        session.ask("订单数")
                requests = session.client.requests
                self.assertEqual([r.attempt for r in requests], list(range(1, n+1)))
                self.assertEqual(len({r.request_id for r in requests}), 1)
                self.assertIsNone(requests[0].feedback)
                if n > 1:
                    self.assertEqual(requests[1].feedback["code"], "UNKNOWN_COLUMN")
                self.assertEqual(session.last_state.llm_calls, n)

    def test_duplicate_failure(self):
        s = self.session("SELECT missing", " SELECT missing ", budget=3)
        with self.assertRaises(RuntimeError):
            s.ask("订单数")
        self.assertEqual(s.last_state.llm_calls, 2)
        self.assertEqual(s.last_state.cache_hits, 1)
        self.assertEqual(s.last_state.sql_executions, 1)
        self.assertEqual(s.last_state.stop_reason, "REPEATED_ERROR")

    def test_render(self):
        s = self.session("SELECT 1 WHERE 0", "SELECT NULL, 0", "SELECT 'a|b', 123")
        self.assertIn("没有匹配记录", s.ask("空表"))
        self.assertIn("| NULL | 0 |", s.ask("空值"))
        self.assertIn(r"| a\|b | 123 |", s.ask("多列"))
        self.assertEqual(len(s.client.requests), 3)

    def test_row_limit(self):
        for n in (100, 101):
            sql = ("SELECT a.id FROM orders a, orders b, orders c, orders d, orders e "
                   f"LIMIT {n}")
            s = self.session(sql)
            if n == 100:
                self.assertEqual(len(s.ask("订单").splitlines()), 102)
            else:
                with self.assertRaisesRegex(ValueError, "100"):
                    s.ask("订单")
                self.assertEqual(s.last_state.llm_calls, 1)

    def test_unauthorized_table_does_not_retry(self):
        s = self.session("SELECT * FROM users_secret")
        with self.assertRaises(ValueError):
            s.ask("查询")
        self.assertEqual(s.last_state.stop_reason, "DENIED")
        self.assertEqual(s.last_state.llm_calls, 1)
        self.assertFalse(s.memory.results)

    def test_settings_and_timeout(self):
        from unittest.mock import patch
        s = self.session("SELECT COUNT(*) FROM orders a, orders b, orders c, orders d, orders e, orders f")
        self.assertEqual(s.settings(), "provider=openai max_attempts=2 sql_timeout=2s max_rows=100")
        with patch("datapilot_agent.resource.sqlite_db.monotonic", side_effect=[0, 3]):
            with self.assertRaisesRegex(ValueError, "超时"):
                s.ask("统计")
        self.assertEqual(len(s.client.requests), 1)
