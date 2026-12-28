"""双模型模拟 HTTP 与真实临时 SQLite，验证根请求的记忆事务。"""
from datetime import date, datetime
from unittest.mock import patch

from datapilot_agent.qa import ChatSession

from tests import test_main_agent as fixture
from tests.test_team import MAR_COUNT, APR_COUNT, SessionCase


class IsolationTests(SessionCase):
    build = fixture.MainTest.build

    def test_multiple_tools_one_turn_and_reset(self):
        chats = self.build([[fixture.call("订单数"), fixture.call("总单量", "b")], "共有三单", "新对话"],
                           "SELECT count(*) FROM orders", "SELECT count(*) FROM orders")
        result = chats.ask("", "分析", True)
        session, agent = chats.sessions[result["session"]]
        self.assertEqual((result["calls"], result["executions"]), (2, 1))
        memory = session.memory
        turn, = memory.conversation.recent_turns(session.conv_id)
        self.assertEqual((turn.question, turn.reply), ("分析", "共有三单"))
        self.assertEqual(turn.request_id, session.tracer.spans[-1]["request_id"])
        self.assertFalse(memory.execution.candidates or memory.results)
        self.assertEqual(sum(s["stage"] == "memory.release" for s in session.tracer.spans), 1)
        self.assertEqual(len(agent.history), 2)
        session.reset()
        self.assertEqual(agent.history, [])
        chats.ask(result["session"], "你好", True)
        self.assertEqual(len(self.sent[-1]["messages"]), 2)

    def test_failed_or_timed_out_child(self):
        for timeout in (True, False):
            with self.subTest(timeout=timeout):
                chats = self.build([[fixture.call("查订单"), fixture.call("查退款", "b")]],
                                   "SELECT 1", "SELECT missing", "SELECT missing")
                original = chats.client.generate

                def generate(request):
                    if timeout and chats.client.requests:
                        raise TimeoutError("private-error")
                    return original(request)

                with patch.object(chats.client, "generate", generate):
                    result = chats.ask("", "分析", True)
                session, agent = chats.sessions[result["session"]]
                self.assertFalse(agent.history)
                self.assertFalse(session.memory.results or session.memory.execution.candidates)
                turn, = session.memory.conversation.recent_turns(session.conv_id)
                self.assertNotEqual(turn.status, "SUCCESS")
                self.assertNotIn("private-error", turn.reply)
                self.assertIsNone(session.memory.business.get_confirmed(session.conv_id))

    def test_main_to_structured_followup(self):
        chats = self.build([[fixture.call("2025年3月订单数")], "两单"], MAR_COUNT, APR_COUNT)
        result = chats.ask("", "查2025年3月订单数", True)
        session, _ = chats.sessions[result["session"]]
        followup = chats.ask(result["session"], "那4月呢？", True)
        self.assertEqual((followup["main_calls"], followup["executions"]), (0, 1))
        self.assertIn("2025年4月", session.client.requests[-1].question)
        self.assertEqual(session.memory.business.get_confirmed(session.conv_id).target.month, "2025-04")
        self.assertEqual(len(session.memory.conversation.recent_turns(session.conv_id)), 2)

    def test_explicit_parent_scope_overrides_last_tool(self):
        chats = self.build([[fixture.call("2025年3月订单数"), fixture.call("2025年4月退款金额", "b")],
                            "两单"], MAR_COUNT, "SELECT 0")
        result = chats.ask("", "2025年3月订单数", True)
        session, _ = chats.sessions[result["session"]]
        state = session.memory.business.get_confirmed(session.conv_id)
        self.assertEqual((state.metric, state.target.month), ("订单数", "2025-03"))

    def test_dual_pending_and_cancellation(self):
        chats = self.build([], "SELECT 0")
        first = chats.ask("", "3月净销售额下降多少", True)
        session, _ = chats.sessions[first["session"]]
        self.assertIn("年份", first["reply"])
        self.assertIsNotNone(session.memory.business.get_pending(session.conv_id))
        reply = chats.ask(first["session"], "2025年，和上月比", True)
        self.assertIn("2025-02", reply["reply"])
        self.assertIsNone(session.memory.business.get_pending(session.conv_id))
        chats.ask(first["session"], "净销售额下降多少", True)
        chats.ask(first["session"], "取消", True)
        self.assertIsNone(session.memory.business.get_pending(session.conv_id))
        self.assertFalse(self.sent)

    def test_reference_date_snapshot_and_override(self):
        session = self.session("SELECT 1")
        with patch("datapilot_agent.qa.datetime") as wall:
            wall.now.side_effect = [datetime(2025, 4, 30, 23, 59), datetime(2025, 5, 1)]
            root = session.root_context()
            session.ask("上月净销售额", context=root)
            self.assertIn("2025年3月", session.client.requests[0].question)
            self.assertEqual(root.child("planner").reference_date, date(2025, 4, 30))
            self.assertEqual(session.root_context().reference_date, date(2025, 5, 1))
            self.assertEqual(wall.now.call_args.args[0].key, "Asia/Shanghai")
            session = ChatSession(session.client, self.db, reference_date=date(2024, 3, 5))
            self.assertEqual(session.root_context().reference_date, date(2024, 3, 5))
            self.assertEqual(session.root_context(reference_date=date(2024, 4, 2)).reference_date,
                             date(2024, 4, 2))
            self.assertEqual(wall.now.call_count, 2)
        with self.assertRaisesRegex(ValueError, "时区"):
            ChatSession(session.client, self.db, timezone="Invalid/Zone")

    def test_dual_direct_reuses_reference_date(self):
        chats = self.build([], "SELECT 0")
        with patch("datapilot_agent.qa.datetime") as wall:
            wall.now.side_effect = [datetime(2025, 3, 31), datetime(2025, 4, 1)]
            first = chats.ask("", "3月净销售额下降多少", True)
            result = chats.ask(first["session"], "2025年，和上月比", True)
            self.assertEqual(wall.now.call_count, 2)
            self.assertIn("2025-02", result["reply"])
