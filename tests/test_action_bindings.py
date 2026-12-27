"""从会话入口检查每个 SQL 流程步骤对意外动作状态的处理。"""
from unittest.mock import patch

from datapilot_agent.action.base import ActionOutput
from datapilot_agent.action.clarify_action import ClarifyAction
from datapilot_agent.action.monthly_action import MonthlyAction
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.results import ReviewDecision
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.action.verify_action import VerifyAction
from datapilot_agent.qa import ChatSession
from datapilot_agent.verification.policy import Policy
from datapilot_agent.verification.risk import Risk
from tests.test_team import ScriptedClient, SessionCase


class ActionBindingTest(SessionCase):
    def test_reject_unexpected_status_before_reading_action_data(self):
        cases = (
            (ClarifyAction, "订单数", ActionOutput.failure("RESOLUTION_ERROR", "解析失败"), "RESOLUTION_ERROR"),
            (SQLAction, "订单数", ActionOutput.unsupported("查询状态非法"), "UNSUPPORTED"),
            (VerifyAction, "订单数", ActionOutput.unsupported("复查状态非法"), "UNSUPPORTED"),
            (VerifyAction, "订单数", ActionOutput.failure("PROBE_ERROR", "无复查结论"), "PROBE_ERROR"),
            (RenderAction, "订单数", ActionOutput.need_clarification("渲染状态非法"), "CLARIFY"),
            (MonthlyAction, "2025年4月比3月净销售额变化多少，按金额",
             ActionOutput.unsupported("月度状态非法"), "UNSUPPORTED"),
        )
        for action, question, result, code in cases:
            with self.subTest(action=action.name, code=code):
                session = ChatSession(ScriptedClient("SELECT 1"), self.db, policy=Policy("I"))
                with patch.object(action, "run", return_value=result):
                    with self.assertRaisesRegex(ValueError, result.message):
                        session.ask(question)
                self.assertEqual(session.last_state.stop_reason, code)
                self.assertLessEqual(len(session.client.requests), 1)

    def test_verify_only_allows_probe_error_to_render_a_warning(self):
        risk = Risk(0, ())
        cases = (
            (ActionOutput.success(ReviewDecision("error", risk)), "动作返回了此步骤无法处理的结果", "INVALID_RESPONSE"),
            (ActionOutput.failure("PROBE_ERROR", "复查失败", data=ReviewDecision("pass", risk),
                                  warning_codes=("PROBE_ERROR",)), "复查失败", "PROBE_ERROR"),
            (ActionOutput.failure("OTHER_ERROR", "其他失败", data=ReviewDecision("error", risk),
                                  warning_codes=("PROBE_ERROR",)), "其他失败", "OTHER_ERROR"),
            (ActionOutput.failure("PROBE_ERROR", "缺少探针警告", data=ReviewDecision("error", risk)),
             "缺少探针警告", "PROBE_ERROR"),
        )
        for result, message, code in cases:
            with self.subTest(result=result):
                session = ChatSession(ScriptedClient("SELECT 1"), self.db, policy=Policy("I"))
                with patch.object(VerifyAction, "run", return_value=result):
                    with self.assertRaisesRegex(ValueError, message):
                        session.ask("订单数")
                self.assertIsNone(session.last_state.decision)
                self.assertEqual(session.last_state.stop_reason, code)
                self.assertEqual(len(session.client.requests), 1)
