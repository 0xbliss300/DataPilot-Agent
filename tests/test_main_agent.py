"""用模拟 HTTP 回放通用模型协议，SQL 经真实临时只读库执行。"""
import json
from unittest.mock import patch

import httpx

from datapilot_agent.action import ActionOutput
from datapilot_agent.agents.main_agent import MainAgent
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.web import Conversations
from tests.test_team import SessionCase, ScriptedClient


def call(q, cid="a"):
    return dict(type="function", id=cid, function=dict(
        name="query_sales", arguments=json.dumps(dict(question=q))))


class MainTest(SessionCase):
    def test_failed_preflight_stops_before_model_or_tools(self):
        session = self.session()
        client = self.build(["should not be called"]).main_factory()
        agent = MainAgent(client, session)
        failure = ActionOutput.failure("INVALID_INPUT", "无法解析查询条件")
        with patch.object(agent, "_resolve", return_value=failure):
            result = agent.receive(("2025年4月订单数", lambda *_: None))
        self.assertEqual(result["reply"], failure.message)
        self.assertEqual((result["main_calls"], result["calls"], result["executions"]), (0, 0, 0))
        self.assertEqual(result["tools"], [])
        self.assertEqual(self.sent, [])
        self.assertIsNone(session.memory.business.get_confirmed(session.conv_id))
        roots = [row for row in session.tracer.spans if row["stage"] == "request"]
        self.assertEqual(len(roots), 1)
        self.assertEqual((roots[0]["status"], roots[0]["stop_reason"]), ("failed", "INVALID_INPUT"))
        self.assertEqual((roots[0]["llm_calls"], roots[0]["tool_calls"]), (0, 0))

    def plan(self, steps):
        return [dict(type="function", id="p", function=dict(name="plan_monthly",
                arguments=json.dumps(dict(start="2025-03", end="2025-04", steps=steps))))]

    def test_partial_replan(self):
        chats = self.build([self.plan(["orders", "net"]), "SPLIT"],
            "SELECT '2025-03',2 UNION ALL SELECT '2025-04',1", "SELECT 0",
            "SELECT '2025-03',13500", "SELECT '2025-04',7000")
        result = chats.ask("", "季度经营分析", True)
        self.assertEqual((result["main_calls"], result["calls"], result["executions"]), (2, 4, 4))
        self.assertIn("205.00", result["reply"])
        self.assertIn("Replanning", [e["name"] for e in result["events"]])

    def test_plan_denied(self):
        chats = self.build([self.plan(["net"])], "DELETE FROM orders")
        result = chats.ask("", "半年分析", True)
        self.assertEqual(result["tools"][0]["reason"], "DENIED")
        self.assertEqual(result["main_calls"], 1)

    def test_plan_range(self):
        chats = self.build([self.plan(["net"]), "RANGE"], "SELECT 0",
                           "SELECT '2025-03',13500 UNION ALL SELECT '2025-04',7000")
        self.assertIn("最高月 2025-03", chats.ask("", "分析", True)["reply"])

    def test_invalid_plan(self):
        chats = self.build([self.plan(["net", "net"])])
        self.assertEqual(chats.ask("", "分析", True)["calls"], 0)

    def test_fake_tool(self):
        chats = self.build([[call("订单数")], "<function_code>query_sales</function_code>退款35元"], "SELECT 2")
        self.assertNotIn("35元", chats.ask("", "查订单", True)["reply"])

    def test_monthly_evidence(self):
        aggregate = call("")
        aggregate["function"] = dict(name="compare_months", arguments=json.dumps(
            dict(target="2025-04", baseline="2025-03")))
        chats = self.build([[aggregate], "退款35元"], "SELECT 35")
        result = chats.ask("", "介绍你的能力。2025年4月相比3月净销售额为什么下降？结合订单数量和退款分析", True)
        self.assertIn("15.00 元", result["reply"])
        self.assertIn("48.15%", result["reply"])
        self.assertEqual(result["executions"], 2)
        self.assertEqual(result["tools"][0]["source"], "fallback")

    def build(self, answers, *sql):
        self.sent = []

        def handler(req):
            self.sent.append(json.loads(req.content))
            answer = answers.pop(0)
            if isinstance(answer, int):
                return httpx.Response(answer, text="private-error")
            msg = dict(role="assistant", content=None)
            if isinstance(answer, list):
                msg["tool_calls"] = answer
            else:
                msg["content"] = answer
            choice = dict(message=msg, finish_reason="tool_calls" if isinstance(answer, list) else "stop")
            return httpx.Response(200, json=dict(choices=[choice]))

        env = dict(OPENAI_MODEL="test", OPENAI_BASE_URL="https://test.invalid/v1", OPENAI_API_KEY="dummy")
        with patch.dict("os.environ", env, clear=True):
            main = MainClient(self.path.parent / ".env", httpx.MockTransport(handler))
        local = ScriptedClient(*sql)
        local.provider = "local"
        return Conversations(local, self.path, lambda: main)

    def test_chat_and_isolation(self):
        chats = self.build(["你好", "记得", "新对话"])
        first = chats.ask("", "我的名字是小王", True)
        self.assertEqual((first["calls"], first["executions"], first["tools"]), (0, 0, []))
        chats.ask(first["session"], "我是谁", True)
        chats.ask("", "我是谁", True)
        self.assertEqual(len(self.sent[1]["messages"]), 4)
        self.assertEqual(len(self.sent[2]["messages"]), 2)
        self.assertIn("error", chats.ask(first["session"], "切换", False))

    def test_tools_and_cache(self):
        chats = self.build([[call("订单数"), call("总单量", "b")], "共有三单"],
                           "SELECT count(*) FROM orders", "SELECT count(*) FROM orders")
        events = []
        result = chats.ask("", "分析", True, events.append)
        self.assertEqual((result["main_calls"], result["calls"], result["executions"]), (2, 2, 1))
        self.assertTrue(result["tools"][1]["attempts"][0]["cached"])
        self.assertEqual(result["reply"], "共有三单")
        observations = self.sent[1]["messages"][-2:]
        self.assertEqual([o["tool_call_id"] for o in observations], ["a", "b"])
        self.assertEqual(json.loads(observations[0]["content"])["rows"], [["3"]])
        self.assertNotIn("SELECT", observations[0]["content"])
        self.assertIn("SQLAnalystAgent", [e["event"]["name"] for e in events])

    def test_denial_and_errors(self):
        chats = self.build([[call("查询订单")]], "DELETE FROM orders")
        self.assertEqual(chats.ask("", "查询用户表", True)["main_calls"], 0)
        denied = chats.ask("", "查询", True)
        self.assertEqual(denied["tools"][0]["reason"], "DENIED")
        self.assertEqual(len(self.sent), 1)
        malformed = call("查询")
        malformed["function"]["name"] = "run_sql"
        for answer in (401, [malformed]):
            failed = self.build([answer]).ask("", "查询", True)
            self.assertEqual(failed["calls"], 0)
            self.assertNotIn("private-error", failed["reply"])

    def test_budget_and_repeat(self):
        chats = self.build([[call("数量")], [call("数量")]], "SELECT 1")
        self.assertIn("重复", chats.ask("", "查一下", True)["reply"])
        chats = self.build([[call(str(i), str(i)) for i in range(4)], "完成"], *["SELECT 1"]*4)
        self.assertIn("上限", chats.ask("", "四项", True)["reply"])
        self.assertEqual(len(self.sent), 1)
