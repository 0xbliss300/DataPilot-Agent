import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.qa import ask
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize


class ChatTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "demo.db"
        initialize(db)
        self.resource = SQLiteResource(db)

    def run_query(self, provider, handler):
        client = ChatClient(provider, "test-model", "https://test.invalid/v1/", "dummy",
                            httpx.MockTransport(handler))
        return ask("每月订单数", client, self.resource)

    def test_openai_repair(self):
        def handler(req):
            self.assertEqual(req.url.path, "/v1/chat/completions")
            self.assertEqual(req.headers["authorization"], "Bearer dummy")
            body = json.loads(req.content)
            data = json.loads(body["messages"][1]["content"])
            self.assertEqual(data["question"], "每月订单数")
            sql = "SELECT bad FROM orders"
            if data["feedback"]:
                self.assertEqual(data["feedback"]["previous_sql"], sql)
                sql = "SELECT substr(day,1,7) AS 月份, count(*) AS 订单数 FROM orders GROUP BY 1"
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": f"```sql\n{sql}\n```"}}]})
        result = self.run_query("openai", handler)
        self.assertIn("| 2025-03 | 2 |", result)
        self.assertIn("| 2025-04 | 1 |", result)

    def test_anthropic(self):
        def handler(req):
            self.assertEqual(req.url.path, "/v1/messages")
            self.assertEqual(req.headers["x-api-key"], "dummy")
            self.assertIn("system", json.loads(req.content))
            return httpx.Response(200, json={"stop_reason": "end_turn", "content": [
                {"type": "text", "text": "SELECT count(*) FROM orders"}]})
        self.assertIn("| 3 |", self.run_query("anthropic", handler))

    def test_denied(self):
        for sql in ["DELETE FROM orders", "SELECT * FROM sqlite_master",
                    "SELECT 1; SELECT 2", "SELECT load_extension('x')",
                    "WITH t AS (SELECT 1) DELETE FROM orders", "SELECT * FROM users_secret"]:
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                self.resource.execute(sql)
        self.assertEqual(self.resource.executions, 0)

    def test_provider_failure(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 401") as error:
            self.run_query("openai", lambda req: httpx.Response(401, text="dummy"))
        self.assertNotIn("dummy", str(error.exception))

    def test_truncated(self):
        with self.assertRaises(RuntimeError):
            self.run_query("anthropic", lambda req: httpx.Response(200, json={
                "stop_reason": "max_tokens", "content": [{"type": "text", "text": "SELECT 1"}]}))
        self.assertEqual(self.resource.executions, 0)

    def test_env(self):
        from unittest.mock import patch
        with TemporaryDirectory() as folder, patch.dict("os.environ", {}, clear=True):
            path = Path(folder) / ".env"
            template = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf8")
            path.write_text(template, encoding="utf8")
            with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
                ChatClient.from_env(path)
            path.write_text(template.replace("LLM_PROVIDER=openai", "LLM_PROVIDER=anthropic")
                            .replace("ANTHROPIC_API_KEY=", "ANTHROPIC_API_KEY=dummy"), encoding="utf8")
            client = ChatClient.from_env(path)
            self.assertEqual(client.provider, "anthropic")
            self.assertEqual(client.key, "dummy")
