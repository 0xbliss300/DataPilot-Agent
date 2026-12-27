"""以可控时钟复现同步步骤跨过总截止时间。"""
import unittest
from unittest.mock import Mock, patch

from datapilot_agent.action.base import ActionOutput
from datapilot_agent.agents.main_agent import MainAgent, SalesTool
from datapilot_agent.agents.planner import PlannerAgent
from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.core.middleware import (
    ActionCall,
    AgentMiddleware,
    BudgetGuardMiddleware,
    MiddlewarePipeline,
)
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.sqlite_db import SQLiteResource
from tests.test_team import ScriptedClient


class ContextDeadlineTest(unittest.TestCase):
    def setUp(self):
        self.session = ChatSession(
            ScriptedClient(), SQLiteResource("deadline-test.db", data_version="deadline-fixture")
        )

    def test_expired_main_request_skips_resolution(self):
        session = self.session
        agent = MainAgent(ScriptedClient(), session, clock=lambda: 1)
        with patch.object(agent, "_resolve") as resolve:
            result = agent.receive(("订单数", Mock(), TimeBudget(0, 1)))
        resolve.assert_not_called()
        self.assertIn("预算", result["reply"])
        self.assertEqual(result["main_calls"], 0)
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "TIMEOUT")

    def test_late_clarification_is_not_dispatched_or_saved(self):
        session = self.session
        now = 0
        agent = MainAgent(ScriptedClient(), session, clock=lambda: now)
        def resolve(*args):
            nonlocal now
            now = 1
            return ActionOutput.need_clarification("请补充时间")

        with patch.object(agent, "_resolve", side_effect=resolve), patch.object(agent, "_direct") as direct:
            result = agent.receive(("2025年4月和3月比一下", Mock(), TimeBudget(0, 1)))
        direct.assert_not_called()
        self.assertIn("预算", result["reply"])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "TIMEOUT")

    def test_late_action_result_does_not_reach_after_hook(self):
        session = self.session
        now = 0
        context = session.root_context(budget=TimeBudget(0, 1))
        observer = AgentMiddleware()
        observer.after_action = Mock()
        pipeline = MiddlewarePipeline([BudgetGuardMiddleware(clock=lambda: now), observer])

        def action():
            nonlocal now
            now = 1
            return "success"

        with self.assertRaises(TimeoutError):
            pipeline.run_action(context, ActionCall("test", None), action)
        observer.after_action.assert_not_called()

    def test_standalone_planner_inherits_session_snapshot_and_shortest_deadline(self):
        clock = lambda: 10
        session = ChatSession(
            ScriptedClient(), SQLiteResource("deadline-test.db", data_version="planning-fixture"),
            request_timeout=5, llm_timeout=2, clock=clock,
        )
        tool = SalesTool(session, Mock(), deadline=13, budget=TimeBudget(10, 14, 10))
        planner = PlannerAgent(ScriptedClient(), tool, Mock(), [], deadline=16)
        baseline = session.root_context()
        context = planner.context
        self.assertEqual(context.conv_id, baseline.conv_id)
        self.assertEqual(context.snapshot_id, baseline.snapshot_id)
        self.assertEqual(context.permission_version, baseline.permission_version)
        self.assertEqual(context.verification, baseline.verification)
        self.assertEqual(context.execution, baseline.execution)
        self.assertEqual(context.llm_timeout, 2)
        self.assertEqual(context.budget, TimeBudget(10, 13, 10))

        def ask(question, *, context, **kwargs):
            self.assertIs(context.budget, planner.context.budget)
            self.assertEqual(context.parent_request_id, planner.context.request_id)
            self.assertEqual(context.snapshot_id, planner.context.snapshot_id)
            self.assertIs(kwargs["clock"], clock)
            raise TimeoutError("查询超时")

        with patch.object(session, "ask", side_effect=ask) as ask_mock:
            with self.assertRaises(TimeoutError):
                planner.query("orders", ["2025-04"])
        ask_mock.assert_called_once()
        self.assertEqual(planner.results[0]["reason"], "TIMEOUT")
