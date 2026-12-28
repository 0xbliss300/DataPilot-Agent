"""结构化追问使用真实只读资源，模型仅作离线回放。"""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, UTC
import sqlite3
from unittest.mock import patch

from datapilot_agent.action.monthly_action import monthly_prompt, reference_sql
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.llm.mock_client import QUERY_B
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.policy import ResourcePolicy
from datapilot_agent.resource.sqlite_db import SQLiteResource
from tests.test_core_framework import FakeClock
from tests.test_team import SessionCase, ScriptedClient


class MemoryIntegrationTests(SessionCase):
    def followup(self):
        session = self.session(QUERY_B, "SELECT 0", "SELECT 0", "SELECT 0")
        for question in ("2025年3月净销售额", "和上月比", "改成退款金额"):
            session.ask(question)
        answer = session.ask("按百分比展示")
        self.assertIn("退款金额", answer)
        self.assertNotIn("净销售额", answer)
        self.assertEqual(session.last_state.business_state.metric, "退款金额")
        self.assertEqual(session.last_state.sql_executions, 2)
        self.assertNotIn("paid_cents", session.client.requests[-1].question)
        return answer

    def test_missing_month_is_not_zero(self):
        answer = self.followup()
        self.assertIn("缺少月份", answer)
        self.assertIn("2025-02", answer)
        self.assertNotIn("%", answer)

    def test_refund_growth(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO orders VALUES (4, '2025-02-28', 2000)")
            db.execute("INSERT INTO refunds VALUES (4, 1000)")
        self.assertIn("+50.00%", self.followup())

    def test_orders_only(self):
        for metric in ("订单数", "实付金额"):
            args = ("2025-04", "2025-03", "百分比", metric)
            self.assertNotIn("退款", monthly_prompt(*args))
            sql = reference_sql(*args)
            self.assertNotIn("refunds", sql)
            resource = SQLiteResource(self.path, policy=ResourcePolicy(allowed_tables={"orders"}))
            session = ChatSession(ScriptedClient(sql), resource)
            answer = session.ask(f"2025年4月比3月{metric}，按百分比展示")
            self.assertIn(metric, answer)
            self.assertEqual(session.last_state.monthly_source, "model")
            with self.assertRaises(ValueError):
                session.ask("改成退款金额")
            self.assertEqual(len(session.client.requests), 1)

    def test_zero_refunds_are_distinct_from_missing_orders(self):
        session = self.session("SELECT 0", "SELECT 0")
        answer = session.ask("2025年3月比4月退款金额，按百分比展示")
        self.assertIn("非正", answer)
        self.assertNotIn("缺少月份", answer)
        self.assertIn("| 2025-04 | 0 |", answer)
        answer = session.ask("2025年4月比3月退款金额，按百分比展示")
        self.assertIn("-100.00%", answer)

    def test_render_timeout_and_denial_preserve_topic(self):
        clock = FakeClock()
        session = ChatSession(ScriptedClient(QUERY_B, "SELECT 7000", "DELETE FROM orders"),
                              self.db, request_timeout=5, clock=clock)
        session.ask("2025年3月净销售额")
        memory = session.memory.business
        original = memory.get_confirmed(session.conv_id)
        self.assertIsNotNone(original)
        render = RenderAction.run

        def slow(*args):
            result = render(*args)
            clock.advance(6)
            return result

        with patch.object(RenderAction, "run", slow), self.assertRaises(TimeoutError):
            session.ask("那4月呢")
        self.assertIs(memory.get_confirmed(session.conv_id), original)
        with self.assertRaises(ValueError):
            session.ask("改成退款金额")
        self.assertIs(memory.get_confirmed(session.conv_id), original)
        self.assertFalse(session.memory.results)

    def test_child_does_not_change_conversation(self):
        session = self.session(QUERY_B, "SELECT 7000")
        session.ask("2025年3月净销售额")
        root = session.root_context()
        memory = session.memory
        original = memory.business.get_confirmed(session.conv_id)
        try:
            session.ask("2025年4月实付金额", context=root.child("sql_analyst"))
            self.assertEqual(len(memory.history[session.conv_id]), 2)
            self.assertIs(memory.business.get_confirmed(session.conv_id), original)
        finally:
            memory.release(root)

    def test_default_and_explicit_units(self):
        april = QUERY_B.replace("04-01", "05-01").replace("03-01", "04-01")
        session = self.session(april, "SELECT 0", "SELECT 0")
        answer = session.ask("2025年4月净销售额，按元展示")
        self.assertIn("70.00", answer)
        self.assertIn("整数分", session.client.requests[-1].question)
        answer = session.ask("和上月比")
        self.assertIn("-65.00 元", answer)
        self.assertIn("-48.15%", answer)
        answer = session.ask("按金额展示")
        self.assertIn("-65.00 元", answer)
        self.assertNotIn("%", answer)

    def test_pending_failure_does_not_consume_conditions(self):
        session = self.session("DELETE FROM orders", "SELECT 0")
        session.ask("3月净销售额下降多少")
        memory = session.memory.business
        pending = memory.get_pending(session.conv_id)
        self.assertIsNotNone(pending)
        with self.assertRaises(ValueError):
            session.ask("2025年，和上月比")
        self.assertIs(memory.get_pending(session.conv_id), pending)
        self.assertIsNone(memory.get_confirmed(session.conv_id))
        self.assertIn("缺少月份", session.ask("2025年，和上月比"))
        self.assertIsNone(memory.get_pending(session.conv_id))

    def test_complex_month_keeps_filter_until_new_topic(self):
        session = self.session("SELECT 2", "SELECT 1", "SELECT 3")
        session.ask("2025年3月实付金额大于1000分的订单数")
        session.ask("那4月呢")
        self.assertEqual(session.client.requests[-1].question, "2025年4月实付金额大于1000分的订单数")
        session.ask("全部订单总金额")
        self.assertNotIn(session.conv_id, session.memory.topics)

    def test_timezone_and_revoked_permission(self):
        session = ChatSession(ScriptedClient(QUERY_B), self.db,
                              reference_date=datetime(2025, 2, 28, 17, tzinfo=UTC),
                              timezone="Asia/Shanghai")
        session.ask("本月净销售额")
        self.assertIn("2025年3月", session.client.requests[-1].question)
        context = replace(session.root_context(), permission_version="restricted")
        with self.assertRaises(ValueError):
            session.ask("和上月比", context=context)
        self.assertEqual(len(session.client.requests), 1)
        self.assertIsNone(session.last_state)
        # 即使重新装配合法上下文，也不能在授权收紧后继承原业务条件。
        with patch.object(self.db, "_policy", ResourcePolicy(allowed_tables={"orders"})):
            with self.assertRaises(ValueError):
                session.ask("和上月比")
        self.assertEqual(len(session.client.requests), 1)
        self.assertEqual(session.last_state.stop_reason, "DENIED")
        with self.assertRaises(ValueError):
            session.root_context(timezone="Unknown/Zone")

    def test_grouped_amounts_preserve_date_and_month(self):
        session = self.session(
            "SELECT '2025-03-01', 8500 UNION ALL SELECT '2025-03-10', 5000",
            "SELECT '2025-03', 1500",
        )
        answer = session.ask("2025年3月按日统计净销售额，按元展示")
        self.assertIn("| 2025-03-01 | 85.00 |", answer)
        self.assertIn("| 2025-03-10 | 50.00 |", answer)
        self.assertIn("净销售额（元）", answer)
        answer = session.ask("按月统计2025年3月退款金额，按元展示")
        self.assertIn("| 2025-03 | 15.00 |", answer)
        self.assertIn("退款金额（元）", answer)

    def test_yuan_fails_closed_for_extra_column(self):
        session = self.session("SELECT 1, 1500")
        with self.assertRaises(ValueError):
            session.ask("2025年3月退款金额，按元展示")
        self.assertIsNone(session.memory.business.get_confirmed(session.conv_id))
