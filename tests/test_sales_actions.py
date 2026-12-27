"""主工具及规划内查询经过统一的动作执行入口。"""
from unittest.mock import Mock, patch

from datapilot_agent.action.base import ActionOutput
from datapilot_agent.action.executor import ActionExecutor
from datapilot_agent.action.sales_actions import MonthlyPlanAction
from datapilot_agent.agents.main_agent import MainAgent, SalesTool
from datapilot_agent.agents.planner import PlannerAgent
from datapilot_agent.core.middleware import BudgetGuardMiddleware, MiddlewarePipeline
from datapilot_agent.resource.errors import QueryDenied
from tests.test_context_entry import Main
from tests.test_team import SessionCase


class SalesActionsTest(SessionCase):
    def test_all_tool_paths_preserve_payload_stage_budget_and_wrap_results(self):
        original = MiddlewarePipeline.run_action
        original_execute = ActionExecutor.execute
        seen = []
        actions = []

        def execute(executor, context, action, payload, **kwargs):
            if action.name.startswith("tool."):
                actions.append((action.name, kwargs["stage"]))
            return original_execute(executor, context, action, payload, **kwargs)

        def record(pipeline, context, call, runner, **kwargs):
            guard = pipeline.get(BudgetGuardMiddleware)
            before = guard.tool_calls
            output = original(pipeline, context, call, runner, **kwargs)
            if call.name.startswith("tool."):
                seen.append((call, context, output, guard.tool_calls - before))
            return output

        plan = {"start": "2025-03", "end": "2025-03", "steps": ["orders"]}
        report = "2025-04和2025-03订单退款净销售额汇总"
        with (patch.object(MiddlewarePipeline, "run_action", record),
              patch.object(ActionExecutor, "execute", execute)):
            for payload, sql in (
                ("订单数", "SELECT 2"),
                (report, "SELECT '2025-03',13500,2,15000,1500 UNION ALL SELECT '2025-04',7000,1,7000,0"),
                (plan, "SELECT '2025-03',2"),
            ):
                session = self.session(sql)
                respond = Mock(side_effect=[({}, [("call", payload)]), ({"content": "完成"}, [])])
                response = MainAgent(Main(respond), session).receive(("查订单数", Mock()))
                self.assertEqual(len(response["tools"]), 1)

        self.assertEqual([(call.name, call.stage) for call, _, _, _ in seen], [
            ("tool.query_sales", "tool.query_sales"),
            ("tool.compare_months", "tool.compare_months"),
            ("tool.query_sales", "planner.query"),
            ("tool.plan_monthly", "planner.run"),
        ])
        self.assertEqual(actions, [
            ("tool.query_sales", "tool.query_sales"),
            ("tool.compare_months", "tool.compare_months"),
            ("tool.plan_monthly", "planner.run"),
            ("tool.query_sales", "planner.query"),
        ])
        self.assertEqual([call.payload for call, _, _, _ in seen[:2]], ["订单数", report])
        self.assertIs(seen[-1][0].payload, plan)
        self.assertIsInstance(seen[-2][0].payload, str)
        self.assertEqual(seen[-2][1].parent_request_id, seen[-1][1].request_id)
        for _, _, output, charged in seen:
            self.assertIsInstance(output, ActionOutput)
            self.assertEqual(output.status, "success")
            self.assertEqual(charged, 1)

    def test_guard_denial_keeps_original_classification_and_skips_sales_tool(self):
        original = BudgetGuardMiddleware.before_action
        original_run = MiddlewarePipeline.run_action
        observed = []

        def guard(middleware, context, action, payload):
            if action == "tool.query_sales":
                raise QueryDenied("拒绝本次查询")
            original(middleware, context, action, payload)

        def record(pipeline, context, call, runner, **kwargs):
            output = original_run(pipeline, context, call, runner, **kwargs)
            if call.name == "tool.query_sales":
                observed.append(output)
            return output

        session = self.session()
        respond = Mock(return_value=({}, [("id", "订单数")]))
        with (patch.object(BudgetGuardMiddleware, "before_action", guard),
              patch.object(MiddlewarePipeline, "run_action", record),
              patch.object(SalesTool, "receive") as run):
            response = MainAgent(Main(respond), session).receive(("查订单数", Mock()))
        run.assert_not_called()
        self.assertEqual(response["tools"], [])
        self.assertEqual(response["reply"], "拒绝本次查询")
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "DENIED")
        self.assertEqual(observed, [ActionOutput.denied("拒绝本次查询")])

    def test_failed_sales_query_reaches_both_action_output_and_legacy_history(self):
        original = MiddlewarePipeline.run_action
        observed = []

        def record(pipeline, context, call, runner, **kwargs):
            output = original(pipeline, context, call, runner, **kwargs)
            if call.name == "tool.query_sales":
                observed.append(output)
            return output

        session = self.session("SELECT unknown_column", budget=1)
        respond = Mock(return_value=({}, [("id", "订单数")]))
        with patch.object(MiddlewarePipeline, "run_action", record):
            response = MainAgent(Main(respond), session).receive(("查订单数", Mock()))
        result, = response["tools"]
        output, = observed
        self.assertIsInstance(output, ActionOutput)
        self.assertEqual(output.status, "failed")
        self.assertEqual(output.error_code, result["reason"])
        self.assertIs(output.data, result)
        self.assertTrue(result["attempts"])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], result["reason"])

    def test_denied_plan_does_not_complete_main_request(self):
        session = self.session()
        plan = {"start": "2025-03", "end": "2025-03", "steps": ["orders"]}
        respond = Mock(return_value=({}, [("plan", plan)]))
        with patch.object(MonthlyPlanAction, "run", return_value=ActionOutput.denied("拒绝规划")):
            response = MainAgent(Main(respond), session).receive(("查订单数", Mock()))
        self.assertEqual(response["reply"], "拒绝规划")
        self.assertEqual(response["tools"], [])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "DENIED")

    def test_planner_does_not_use_residual_rows_from_failed_query(self):
        result = {"reason": "BUDGET_EXHAUSTED", "reply": "已达到上限",
                  "table": {"rows": [["2025-03", "2"]]}}
        tool = Mock()
        tool.session = tool.budget = tool.deadline = tool.parent = None
        tool.receive_planned.return_value = result
        results = []
        planner = PlannerAgent(Main(Mock()), tool, Mock(), results)
        self.assertIsNone(planner.query("orders", ["2025-03"]))
        self.assertEqual(results, [result])
