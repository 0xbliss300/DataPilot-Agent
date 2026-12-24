"""本地协议和 Day03 查询边界，全部使用离线数据。"""
import json
from unittest.mock import patch

import httpx

from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.qa import ChatSession
from tests.test_team import SessionCase


class LocalTest(SessionCase):
    def test_local_protocol(self):
        def handler(req):
            self.assertEqual(req.url.path, "/v1/chat/completions")
            self.assertNotIn("authorization", req.headers)
            body = json.loads(req.content)
            self.assertEqual(body["model"], "sft-v3-e2")
            self.assertEqual(body["temperature"], 0)
            self.assertEqual(body["max_tokens"], 256)
            message, = body["messages"]
            self.assertIn("orders(id,day,paid_cents)", message["content"])
            self.assertNotIn("products", message["content"])
            self.assertTrue(message["content"].endswith("问题：订单数"))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": "SELECT count(*) FROM orders"}}]})

        with patch.dict("os.environ", {"LLM_PROVIDER": "local"}, clear=True):
            client = ChatClient.from_env(self.path.parent / ".env")
        client.transport = httpx.MockTransport(handler)
        self.assertIn("| 3 |", ChatSession(client, self.db).ask("订单数"))
        self.assertEqual(self.db.executions, 1)
        with self.assertRaises(ValueError):
            ChatClient("local", "x", "https://example.com/v1", "")

    def test_clarify_and_resume(self):
        s = self.session("SELECT 0", "SELECT 0", "SELECT 0")
        self.assertIn("基准月", s.ask("净销售额下降多少？"))
        self.assertEqual(self.db.executions, 0)
        self.assertIn("-48.15%", s.ask("2025年4月和3月，按百分比"))
        self.assertEqual(s.last_state.sql_executions, 2)
        self.assertEqual(s.last_state.llm_calls, 1)
        self.assertEqual(s.last_state.monthly_source, "fallback")
        self.assertIn("-6500 分", s.ask("2025年4月比3月净销售额下降多少，按金额"))
        self.assertIn("缺少月份", s.ask("2025年4月比2月净销售额下降多少，按金额"))
        s.ask("净销售额下降多少")
        s.reset()
        self.assertFalse(s.memory.pending_comparison)

    def test_monthly(self):
        s = self.session("SELECT '2025-04',7000 UNION ALL SELECT '2025-03',13500")
        text = s.ask("按月统计2025年3月和4月的净销售额，列出月份和净销售额。")
        self.assertIn("| 2025-03 | 13500 |", text)
        self.assertIn("| 2025-04 | 7000 |", text)
        self.assertEqual(self.db.executions, 2)
        self.assertEqual(s.last_state.monthly_source, "model")

    def test_denied_monthly(self):
        s = self.session("DELETE FROM orders")
        with self.assertRaises(ValueError):
            s.ask("按月统计2025年3月和4月的净销售额")
        self.assertEqual(s.last_state.stop_reason, "DENIED")
        # 权限预检在调用资源前即拒绝，且不会进入两月兜底查询。
        self.assertEqual(s.last_state.sql_executions, 0)
        self.assertEqual(self.db.executions, 0)

    def test_early_return(self):
        s = self.session()
        self.assertIn("暂不支持", s.ask("按品类统计销量"))
        with self.assertRaises(ValueError):
            s.ask("查询用户表")
        self.assertEqual(s.last_state.stop_reason, "DENIED")
        self.assertEqual(self.db.executions, 0)
        self.assertFalse(s.client.requests)
