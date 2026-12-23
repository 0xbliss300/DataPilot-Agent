"""用脚本客户端验证网页结果复用、拒绝及会话隔离。"""
import json
from threading import Thread

import httpx

from datapilot_agent.web import make_server
from tests.test_team import ScriptedClient, SessionCase


class WebTest(SessionCase):
    def setUp(self):
        super().setUp()
        client = ScriptedClient("SELECT missing", "SELECT 0, NULL", "DELETE FROM orders")
        client.provider = "local"
        server = self.enterContext(make_server(client, self.path, port=0))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.http = self.enterContext(httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False))

    def test_chat(self):
        result = self.http.post("/api/chat", json={"question": "测试"}).json()
        self.assertEqual(result["table"]["rows"], [["0", None]])
        self.assertEqual(result["executions"], 2)
        self.assertEqual([x["sql"] for x in result["attempts"]], ["SELECT missing", "SELECT 0, NULL"])
        denial = self.http.post("/api/chat", json={"question": "查询"}).json()
        self.assertEqual(denial["attempts"][0]["status"], "denied")
        self.assertIsNone(denial["table"])

    def test_sessions(self):
        first = self.http.post("/api/chat", json={"question": "净销售额下降多少"}).json()
        self.assertEqual(first["attempts"], [])
        other = self.http.post("/api/chat", json={"question": "那4月呢？"}).json()
        self.assertNotEqual(first["session"], other["session"])
        answer = self.http.post("/api/chat", json={"session": first["session"],
                                "question": "2025年4月比3月，按百分比"}).json()
        self.assertEqual((answer["calls"], answer["executions"]), (2, 3))
        self.assertIn("-48.15%", answer["reply"])

    def test_boundaries(self):
        self.assertEqual(self.http.get("/").status_code, 200)
        self.assertEqual(self.http.get("/.env").status_code, 404)
        self.assertEqual(self.http.post("/api/chat", json={"sql": "SELECT 1"}).status_code, 400)
        self.assertEqual(self.http.post("/api/chat", headers={"Origin": "https://example.com"},
                                        json={"question": "测试"}).status_code, 403)

    def test_progress_and_missing_key(self):
        response = self.http.post("/api/chat", json={"question": "测试", "dual": True})
        self.assertIn("error", response.json())
        response = self.http.post("/api/chat", headers={"Accept": "application/x-ndjson"},
                                  json={"question": "测试"})
        packets = [json.loads(line) for line in response.iter_lines()]
        final = packets[-1]["result"]
        self.assertEqual(final["events"], [p["event"] for p in packets[:-1]])
        self.assertEqual(final["calls"], 2)
        self.assertEqual(final["main_calls"], 0)
