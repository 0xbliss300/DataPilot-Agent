"""从单动作和 SQL 会话入口验证共同的生命周期约束。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.action.tool_action import ToolAction
from datapilot_agent.agents.date_agent import DateAgent, DateRequest
from datapilot_agent.agents.sql_analyst import SQLAnalystAgent
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.errors import AgentReviewError, ContractViolationError
from datapilot_agent.core.message import AgentMessage, AgentReviewInfo
from datapilot_agent.llm.contracts import GenerateSQLRequest
from datapilot_agent.memory import AgentMemory
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.resource.tool import date_tools
from tests import test_team


class SingleActionBoundaryTest(TestCase):
    def test_review_cannot_approve_with_a_truthy_non_boolean(self):
        action = ToolAction(date_tools())
        agent = DateAgent().bind(AgentContext("conv", "req", "mock"), AgentMemory(), action=action).build()
        with patch.object(agent, "review", return_value=AgentReviewInfo("false")), \
                patch.object(agent, "finalize", wraps=agent.finalize) as finish:
            with self.assertRaises(AgentReviewError):
                agent.receive(DateRequest("2025-02", -1))
            finish.assert_not_called()


class SQLWorkflowBoundaryTest(test_team.SessionCase):
    def test_sql_review_cannot_approve_with_an_untyped_result(self):
        session = self.session("SELECT 3")
        with patch.object(SQLAnalystAgent, "review", return_value=SimpleNamespace(approved=True)):
            with self.assertRaises(AgentReviewError):
                session.ask("订单数")
        self.assertEqual(session.last_state.stop_reason, "INVALID_RESPONSE")
        self.assertEqual(session.last_state.llm_calls, 1)

    def test_sql_finalizes_the_rendered_reply_once(self):
        session = self.session("SELECT 3")
        received = []

        def finalize(agent, reply):
            received.append(reply)
            self.assertIs(type(reply), AgentMessage)
            self.assertIn("| 3 |", reply.content)
            return AgentMessage("analyst", "最终回复", reply.review)

        with patch.object(SQLAnalystAgent, "finalize", finalize):
            self.assertEqual(session.ask("订单数"), "最终回复")
        self.assertEqual(len(received), 1)
        self.assertEqual(session.last_state.stop_reason, "SUCCESS")

    def test_sql_invalid_finalize_result_fails_before_success(self):
        for reply in (None, AgentMessage("analyst", "  ")):
            with self.subTest(reply=reply):
                session = self.session("SELECT 3")
                with patch.object(SQLAnalystAgent, "finalize", return_value=reply):
                    with self.assertRaises(ContractViolationError):
                        session.ask("2025年4月订单数")
                self.assertEqual(session.last_state.stop_reason, "INVALID_RESPONSE")
                self.assertIsNone(session.memory.business.get_confirmed(session.conv_id))

    def test_sql_finalize_is_skipped_for_failure_denial_or_clarification(self):
        with patch.object(SQLAnalystAgent, "finalize") as finish:
            denied = self.session("SELECT * FROM users_secret")
            with self.assertRaises(ValueError):
                denied.ask("查询")
            exhausted = self.session("SELECT missing", budget=1)
            with self.assertRaises(ValueError):
                exhausted.ask("订单数")
            waiting = self.session()
            waiting.ask("3月净销售额下降多少")
            self.assertIsNotNone(waiting.memory.business.get_pending(waiting.conv_id))
            self.assertEqual(waiting.last_state.llm_calls, 0)
            finish.assert_not_called()

    def test_sql_monthly_finalizes_the_reference_checked_reply_once(self):
        session = self.session("SELECT 0")
        with patch.object(SQLAnalystAgent, "finalize", side_effect=lambda reply: reply) as finish:
            answer = session.ask("2025年3月比4月退款金额，按百分比展示")
        self.assertEqual(session.last_state.monthly_source, "fallback")
        finish.assert_called_once_with(AgentMessage("analyst", answer))

    def test_sql_model_failure_does_not_reuse_usage(self):
        session = self.session("SELECT 3")
        session.client.last_usage = (10, 5)
        session.ask("订单数")
        with patch.object(session.client, "generate", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            session.ask("订单数")
        self.assertEqual(session.last_state.llm_calls, 1)
        summary = session.tracer.summaries[-1]
        self.assertIsNone(summary["total_tokens"])
        self.assertEqual(summary["usage_reported_calls"], 0)

    def test_model_budget_expiry_before_call_without_tracing(self):
        client = test_team.ScriptedClient("SELECT 3")
        context = AgentContext("conv", "req", client.model, provider=client.provider)
        memory = AgentMemory()
        agent = SQLAnalystAgent().bind(context, memory, client, SQLAction(self.db, memory), RenderAction()).build()
        request = GenerateSQLRequest("req", client.model, "sqlite", "订单数",
                                     SchemaResource.tables(), list(SchemaResource.rules))
        with patch.object(AgentContext, "stage_timeout", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                agent.receive(request)
        self.assertEqual(agent.state.stop_reason, "TIMEOUT")
        self.assertEqual(agent.state.llm_calls, 0)
