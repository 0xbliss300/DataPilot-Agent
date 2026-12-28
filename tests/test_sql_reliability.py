"""Day05 首轮错误及增强验证边界。"""
from pathlib import Path
import sys
from unittest.mock import patch

import httpx

from datapilot_agent.core.sql_precheck import precheck_sql
from datapilot_agent.core.sql_validation import diagnose
from datapilot_agent.llm.contracts import GenerateSQLRequest
from datapilot_agent.llm.vllm_client import VLLMClient
from datapilot_agent.qa import online_settings
from datapilot_agent.resource.errors import QueryDenied
from datapilot_agent.resource.schema import SchemaResource
from tests.test_team import SessionCase, ScriptedClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.policy import ResourcePolicy
from datapilot_agent.resource.sqlite_db import SQLiteResource


class ReliabilityTests(SessionCase):
    def test_repair_before_driver(self):
        for sql, code, hint in [
            ("SELECT TO_CHAR(day,'YYYY-MM') FROM orders", "DIALECT_MISMATCH", "substr"),
            ("SELECT order_id FROM orders", "COLUMN_TABLE_MISMATCH", "orders.id"),
            ("SELECT o.missing FROM orders o", "UNKNOWN_COLUMN", "orders.id"),
            ("SELECT x.id FROM orders o", "UNKNOWN_ALIAS", "别名"),
            ("SELECT id FROM orders a JOIN orders b ON a.id=b.id", "AMBIGUOUS_COLUMN", "别名"),
        ]:
            with self.subTest(code=code):
                s = ChatSession(ScriptedClient(sql, "SELECT id FROM orders"), self.db, sql_validation=True)
                s.ask("列出订单编号")
                feedback = s.client.requests[1].feedback
                self.assertEqual(feedback["code"], code)
                self.assertIn(hint, feedback["hint"])
                self.assertEqual(s.last_state.sql_executions, 1)
                summary = s.tracer.summaries[-1]
                self.assertEqual(summary["precheck_rejection_count"], 1)
                self.assertTrue(summary["repair_success"])
                self.assertNotIn(sql, str(s.tracer.spans))

    def test_denial_precedes_repair(self):
        db = SQLiteResource(self.path, policy=ResourcePolicy(allowed_columns={"orders": ("id","day")},
                                                            allowed_functions={"count"}))
        for fragment in ["FROM refunds", "FROM orders; DELETE FROM orders",
                         ", paid_cents FROM orders", ", sum(id) FROM orders", "FROM users"]:
            s = ChatSession(ScriptedClient("SELECT YEAR(day) " + fragment), db, sql_validation=True)
            with self.assertRaises(ValueError):
                s.ask("列出订单编号")
            self.assertEqual(s.last_state.stop_reason, "DENIED")
            self.assertEqual(s.last_state.llm_calls, 1)
            self.assertEqual(s.last_state.sql_executions, 0)

    def test_quoted_and_nested(self):
        for sql in [
            'SELECT "id" AS "订单编号" FROM orders ORDER BY "订单编号"',
            "SELECT 'YEAR(day)' AS note FROM orders /* TO_CHAR(day) */",
            "WITH c(x) AS (SELECT id FROM orders) SELECT x FROM c",
            "WITH year(x) AS (SELECT id FROM orders) SELECT x FROM year",
            "SELECT o.id FROM orders o WHERE EXISTS (SELECT 1 FROM refunds r WHERE r.order_id=o.id)",
            "SELECT x.amount FROM (SELECT SUM(paid_cents) AS amount FROM orders) x",
            "SELECT o.[id] FROM main.orders AS o",
        ]:
            with self.subTest(sql=sql):
                self.assertIsNone(diagnose(sql, self.db.schema, self.db.policy))
        for sql in ['SELECT "ghost" FROM orders', 'SELECT [ghost] FROM orders',
                    'WITH c AS (SELECT id FROM orders) SELECT missing FROM c']:
            self.assertEqual(diagnose(sql, self.db.schema, self.db.policy)[0], "UNKNOWN_COLUMN")

    def test_foreign_functions_never_become_executable(self):
        for expr, suggestion in [("YEAR(day)", "%Y"), ("MONTH(day)", "%m"),
                                 ("DATE_FORMAT(day,'%Y-%m')", "strftime"),
                                 ("NVL(id,0)", "coalesce"), ("TO_CHAR(day,'YYYY')", "%Y")]:
            sql = "SELECT " + expr + " FROM orders"
            with self.assertRaises(QueryDenied):
                precheck_sql(sql)
            s = ChatSession(ScriptedClient(sql, "SELECT id FROM orders"), self.db, sql_validation=True)
            s.ask("列出订单编号")
            self.assertIn(suggestion, s.client.requests[-1].feedback["hint"])
            self.assertEqual(s.tracer.summaries[-1]["dialect_error_count"], 1)
            self.assertFalse(s.tracer.summaries[-1]["first_attempt_success"])
            self.assertTrue(s.tracer.summaries[-1]["final_success"])

    def test_restricted_prompt_and_feedback(self):
        db = SQLiteResource(self.path, policy=ResourcePolicy(allowed_columns={"orders": ("id", "day")},
                                                            allowed_functions={"count"}))
        s = ChatSession(ScriptedClient("SELECT YEAR(day) FROM orders", "SELECT id FROM orders"),
                        db, prompt_version="sql-local-schema-v2")
        s.ask("列出订单编号")
        for hidden in ("paid_cents", "refunds", "order_id", "strftime", "substr", "coalesce"):
            self.assertNotIn(hidden, str(s.client.requests))
        self.assertIn("主键", str(s.client.requests))
        self.assertEqual(s.last_state.sql_executions, 1)

    def test_repetition_stops_without_query(self):
        fail = "SELECT bad_secret FROM orders"
        s = ChatSession(ScriptedClient(fail, fail), self.db, sql_validation=True, max_attempts=3)
        with self.assertRaises(RuntimeError):
            s.ask("列出订单编号")
        self.assertEqual(s.last_state.stop_reason, "REPEATED_ERROR")
        self.assertEqual(s.last_state.sql_executions, 0)
        self.assertNotIn("bad_secret", str(s.tracer.spans))
        self.assertNotIn("bad_secret", s.client.requests[1].feedback["hint"])
        self.assertEqual(s.tracer.summaries[-1]["schema_error_count"], 2)
        self.assertFalse(s.tracer.summaries[-1]["repair_success"])

    def test_local_versions(self):
        for provider in ("local", "vllm"):
            version = f"sql-{provider}-schema-v2"
            client, cfg = online_settings(self.path.parent, provider=provider, model_version="m",
                                          prompt_version=version)
            self.assertEqual(client.prompt_version, version)
            self.assertTrue(ChatSession(client, self.db, config=cfg).sql_validation)
            schema = SchemaResource()
            req = GenerateSQLRequest("a", "m", "sqlite", "按月返回订单数", schema.tables(),
                                     schema.prompt_rules(version))
            prompt = client.local_prompt(req)
            self.assertIn("substr", prompt)
            self.assertNotIn("refunds", prompt)
            self.assertNotIn("按年", prompt)
            req.question = "按订单返回净额和退款"
            self.assertIn("refunds.order_id", client.local_prompt(req))
            with self.assertRaises(ValueError):
                client.with_prompt("sql-unknown-v2")

    def test_local_validation_independent_of_prompt(self):
        client = VLLMClient("m")
        self.assertEqual(client.prompt_version, "sql-vllm-v1")
        self.assertTrue(ChatSession(client, self.db).sql_validation)
        self.assertFalse(ChatSession(client, self.db, sql_validation=False).sql_validation)

    def test_legacy_path_is_reproducible(self):
        s = ChatSession(ScriptedClient("SELECT missing FROM orders", "SELECT id FROM orders"),
                        self.db, prompt_version="sql-local-v1", sql_validation=False)
        s.ask("列出订单编号")
        self.assertEqual(s.last_state.sql_executions, 2)
        self.assertEqual(s.tracer.summaries[-1]["precheck_rejection_count"], 0)

    def test_paired_scoring(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"scripts"), *sys.path]):
            import day051
        self.assertEqual(sum(map(len, day051.CASES.values())), 40)
        sqls = iter(["SELECT order_id FROM orders", "SELECT id FROM orders ORDER BY id"])

        def handle(request):
            return httpx.Response(200, json=dict(model="m", usage=dict(prompt_tokens=8, completion_tokens=3),
                                  choices=[dict(finish_reason="stop", message=dict(content=next(sqls)))]))

        client = day051.PairedClient(VLLMClient("m", transport=httpx.MockTransport(handle)))
        rows = [day051.run_case(client, self.db, group, "column-2", *day051.CASES["column"][1])
                for group in "AC"]
        result = day051.summarize(rows, "C")
        self.assertEqual((result["first"], result["final"], result["repaired"]), (0, 1, 1))
        self.assertEqual((result["real_calls"], result["input_tokens"], result["sql_calls"]), (1, 16, 1))
        self.assertEqual(client.calls, 2)
        self.assertNotIn("SELECT", str(rows))
