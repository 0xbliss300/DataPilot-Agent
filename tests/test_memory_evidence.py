"""主模型业务声明须有同轮成功查询的条件支持。"""
import json
from unittest.mock import patch

from datapilot_agent.core.middleware import MiddlewarePipeline

from tests import test_main_agent as fixture
from tests.test_team import FEB_COUNT, SessionCase


class MemoryEvidenceTests(SessionCase):
    build = fixture.MainTest.build

    def test_mismatched_tool_does_not_replace_confirmed_or_pending(self):
        chats = self.build(
            [[fixture.call("2025年2月订单数")], "两单",
             [fixture.call("2025年4月退款金额")], "实测回复"],
            FEB_COUNT, "SELECT 0",
        )
        first = chats.ask("", "2025年2月订单数", True)
        session, agent = chats.sessions[first["session"]]
        chats.ask(first["session"], "3月净销售额下降多少", True)
        memory = session.memory
        confirmed = memory.business.get_confirmed(session.conv_id)
        pending = memory.business.get_pending(session.conv_id)
        self.assertIsNotNone(confirmed)
        self.assertIsNotNone(pending)

        failed = chats.ask(first["session"], "2025年3月订单数", True)
        self.assertIn("匹配", failed["reply"])
        self.assertIs(memory.business.get_confirmed(session.conv_id), confirmed)
        self.assertIs(memory.business.get_pending(session.conv_id), pending)
        self.assertNotIn("实测回复", str(agent.history))
        self.assertNotEqual(memory.conversation.recent_turns(session.conv_id)[-1].status, "SUCCESS")

    def test_data_answer_without_tool_is_not_kept_in_history(self):
        chats = self.build(["2025年3月净销售额为1234元"])
        result = chats.ask("", "2025年3月净销售额是多少？", True)
        session, agent = chats.sessions[result["session"]]
        self.assertNotIn("1234", result["reply"])
        self.assertFalse(agent.history)
        self.assertNotEqual(session.memory.conversation.recent_turns(session.conv_id)[-1].status, "SUCCESS")

    def test_tool_with_different_dimension_does_not_confirm(self):
        chats = self.build([[fixture.call("2025年3月订单数")], "共有两单"], "SELECT 2")
        result = chats.ask("", "按日统计2025年3月订单数", True)
        self.assertIn("匹配", result["reply"])

    def test_common_prefix_and_different_year_still_require_match(self):
        chats = self.build([[fixture.call("2024年3月订单数")], "共有两单"], "SELECT 2")
        result = chats.ask("", "查2025年3月订单数", True)
        self.assertIn("匹配", result["reply"])

    def test_day_query_cannot_be_answered_by_month_total(self):
        chats = self.build([[fixture.call("2025年3月订单数")], "共有两单"], "SELECT 2")
        result = chats.ask("", "2025年3月12日订单数", True)
        self.assertIn("匹配", result["reply"])

    def test_comparison_with_swapped_months_does_not_confirm(self):
        aggregate = fixture.call("")
        aggregate["function"] = dict(name="compare_months", arguments=json.dumps(
            dict(target="2025-03", baseline="2025-04")))
        chats = self.build([[aggregate]], "SELECT 0")
        result = chats.ask("", "2025年4月比2025年3月净销售额变化多少", True)
        self.assertIn("匹配", result["reply"])

    def test_planner_range_must_match_named_quarter(self):
        for last in ("2025-02", "2025-03"):
            with self.subTest(last=last):
                plan = fixture.MainTest.plan(self, ["net"])
                plan[0]["function"]["arguments"] = json.dumps(
                    dict(start="2025-01", end=last, steps=["net"]))
                rows = "SELECT '2025-01',100 UNION ALL SELECT '2025-02',200"
                if last == "2025-03":
                    rows += " UNION ALL SELECT '2025-03',300"
                chats = self.build([plan], rows)
                result = chats.ask("", "2025年第一季度净销售额分析", True)
                session, _ = chats.sessions[result["session"]]
                turn, = session.memory.conversation.recent_turns(session.conv_id)
                self.assertEqual(turn.status, "SUCCESS" if last == "2025-03" else "METRIC_MISMATCH")
                self.assertIsNone(session.memory.business.get_confirmed(session.conv_id))

    def test_concept_and_model_clarification_can_answer_without_tools(self):
        chats = self.build(["净销售额是实付减退款。", "请补充查询的月份。"])
        concept = chats.ask("", "净销售额怎么计算？", True)
        self.assertIn("实付减退款", concept["reply"])
        result = chats.ask(concept["session"], "查订单数", True)
        session, _ = chats.sessions[result["session"]]
        self.assertEqual(result["reply"], "请补充查询的月份。")
        self.assertEqual(session.memory.conversation.recent_turns(session.conv_id)[-1].status, "CLARIFY")

    def test_structured_scalar_reply_and_history_use_query_value(self):
        for question, tool, sql, expected in (
            ("2025年3月订单数", "2025年3月订单数", "SELECT 2", "| 2 |"),
            ("2025年3月净销售额，单位元", "2025年3月净销售额", "SELECT 250", "| 2.50 |"),
            ("2025年3月净销售额", "2025年3月净销售额", "SELECT NULL", "| NULL |"),
            ("2025年3月净销售额", "2025年3月净销售额", "SELECT 2 WHERE 0", "没有匹配记录"),
        ):
            with self.subTest(question=question, sql=sql):
                chats = self.build([[fixture.call(tool)], "2025年3月结果是999。"], sql)
                result = chats.ask("", question, True)
                session, agent = chats.sessions[result["session"]]
                self.assertIn(expected, result["reply"])
                self.assertNotIn("999", result["reply"])
                self.assertNotIn("999", str(agent.history))
                self.assertEqual(session.memory.conversation.recent_turns(session.conv_id)[-1].status, "SUCCESS")

    def test_final_scalar_render_uses_middleware(self):
        original = MiddlewarePipeline.run_action
        observed = []

        def observe(pipeline, context, call, runner, **kwargs):
            if call.stage == "main.render":
                observed.append((context.agent_name, call.name))
            return original(pipeline, context, call, runner, **kwargs)

        question = "2025年3月订单数"
        chats = self.build([[fixture.call(question)], "共有两单"], "SELECT 2")
        with patch.object(MiddlewarePipeline, "run_action", observe):
            result = chats.ask("", question, True)
        self.assertIn("| 2 |", result["reply"])
        self.assertEqual(observed, [("main", "render")])
