"""主入口澄清与工具预算经统一守卫。"""
from unittest.mock import Mock, patch

from datapilot_agent.action.clarify_action import ClarifyAction
from datapilot_agent.agents.main_agent import MainAgent
from datapilot_agent.agents.planner import PlannerAgent
from datapilot_agent.core.errors import BudgetExhaustedError
from datapilot_agent.core.middleware import MiddlewarePipeline
from tests.test_context_entry import Main
from tests.test_team import SessionCase


class MainMiddlewareTest(SessionCase):
    def test_preflight_permission_guard_short_circuits_clarification(self):
        session = self.session()
        respond = Mock()
        with patch.object(ClarifyAction, "run") as run:
            MainAgent(Main(respond), session).receive(("查询用户密码", Mock()))
        run.assert_not_called()
        respond.assert_not_called()
        self.assertEqual([s["stage"] for s in session.tracer.spans], ["request"])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "DENIED")

    def test_direct_clarification_is_resolved_once(self):
        session = self.session()
        respond = Mock()
        resolve = ClarifyAction.run
        with patch.object(ClarifyAction, "run", autospec=True, side_effect=resolve) as run:
            MainAgent(Main(respond), session).receive(("4月呢", Mock()))
        run.assert_called_once()
        respond.assert_not_called()
        spans = session.tracer.spans
        self.assertEqual([s["stage"] for s in spans].count("request"), 1)
        self.assertEqual([s["stage"] for s in spans].count("memory.resolve"), 1)
        self.assertEqual(spans[-1]["stop_reason"], "MISSING_TOPIC")

    def test_ordinary_root_and_child_each_resolve_through_pipeline(self):
        session = self.session("SELECT 1")
        respond = Mock(side_effect=[({}, [("id", "订单数")]), ({"content": "完成"}, [])])
        run_action = MiddlewarePipeline.run_action
        seen = []

        def record(pipeline, context, call, runner, **kwargs):
            if call.name == "clarify":
                seen.append((context.request_id, context.parent_request_id))
            return run_action(pipeline, context, call, runner, **kwargs)

        with patch.object(MiddlewarePipeline, "run_action", record):
            MainAgent(Main(respond), session).receive(("查订单数", Mock()))
        root, child = seen
        self.assertIsNone(root[1])
        self.assertEqual(child[1], root[0])
        self.assertNotEqual(child[0], root[0])
        self.assertIn((root[0], "memory.resolve"), [
            (s["request_id"], s["stage"]) for s in session.tracer.spans
        ])

    def test_over_budget_batch_runs_no_queries(self):
        session = self.session()
        respond = Mock(return_value=({}, [(str(i), f"指标 {i}") for i in range(5)]))
        result = MainAgent(Main(respond), session).receive(("查五项指标", Mock()))
        self.assertEqual(result["tools"], [])
        self.assertEqual(session.client.requests, [])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "BUDGET_EXHAUSTED")

    def test_planner_budget_is_per_run_and_ignores_existing_results(self):
        result = {"reason": "SUCCESS", "table": {"rows": [["2025-03", "2"]]}}
        tool = Mock()
        tool.session = tool.budget = tool.deadline = tool.parent = None
        tool.receive_planned.return_value = result
        results = [result] * 8
        planner = PlannerAgent(Main(Mock()), tool, Mock(), results)
        plan = {"start": "2025-03", "end": "2025-03", "steps": ["orders"]}
        for _ in range(2):
            planner.replans = 2
            self.assertIn("2 单", planner.receive(plan))
            self.assertEqual(planner.replans, 0)
        self.assertEqual(len(results), 10)

    def test_planner_budget_counts_prior_main_queries(self):
        tool = Mock()
        tool.session = tool.budget = tool.deadline = tool.parent = None
        tool.receive_planned.return_value = {"reason": "SUCCESS", "table": None}
        planner = PlannerAgent(Main(Mock()), tool, Mock(), [], prior_main_queries=3)
        for month in range(1, 6):
            planner.query("orders", [f"2025-{month:02d}"])
        with self.assertRaises(BudgetExhaustedError):
            planner.query("orders", ["2025-06"])
        self.assertEqual(tool.receive_planned.call_count, 5)

    def test_planner_rejects_invalid_prior_query_counts(self):
        for count in (-1, 9, 1.0, True):
            with self.subTest(count=count), self.assertRaises(ValueError):
                PlannerAgent(Main(Mock()), object(), Mock(), [], prior_main_queries=count)

    def test_planner_replans_only_with_capacity_and_reserves_entire_split(self):
        plan = {"start": "2025-03", "end": "2025-04", "steps": ["orders"]}
        for prior, replan_calls in ((7, 0), (6, 1)):
            with self.subTest(prior=prior):
                tool = Mock()
                tool.session = tool.budget = tool.deadline = tool.parent = None
                tool.receive_planned.return_value = {"reason": "SUCCESS", "table": None}
                respond = Mock(return_value=({"content": "SPLIT"}, []))
                planner = PlannerAgent(Main(respond), tool, Mock(), [], prior_main_queries=prior)
                with self.assertRaises(BudgetExhaustedError):
                    planner.receive(plan)
                self.assertEqual(respond.call_count, replan_calls)
                tool.receive_planned.assert_called_once()
