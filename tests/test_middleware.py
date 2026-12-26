"""Middleware 全链路治理专项测试：覆盖洋葱顺序、单一错误分类源、权限预检纵深防御与循环/预算一致性。"""

from contextlib import contextmanager
import json
import sqlite3
import unittest
from unittest.mock import patch

import httpx

from datapilot_agent.action.results import ClarifyResult
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.agents.main_agent import MainAgent
from datapilot_agent.agents.planner import PlannerAgent
from datapilot_agent.agents.sql_analyst import SQLAnalystAgent
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.errors import (
    BudgetExhaustedError,
    ContractViolationError,
    LoopDetectedError,
    classify_error,
)
from datapilot_agent.core.middleware import (
    ActionCall,
    AgentMiddleware,
    BudgetGuardMiddleware,
    ContractGuardMiddleware,
    LoopGuardMiddleware,
    MiddlewarePipeline,
    PermissionGuardMiddleware,
    TracingMiddleware,
)
from datapilot_agent.core.sql_precheck import precheck_sql
from datapilot_agent.core.state import RunState
from datapilot_agent.core.team import AgentTeam
from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.llm.contracts import GenerateSQLRequest, GenerateSQLResponse
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.base import QueryDenied
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.tracer.tracer import Tracer
from datapilot_agent.verification.policy import Policy
from datapilot_agent.web import Conversations
from tests.test_core_framework import FakeClock, SpyResource
from tests.test_team import ScriptedClient, SessionCase
from tests.test_verification import BAD, GOOD, QUESTION


def _make_request(request_id="req-mw", model_version="test", question="统计订单数", attempt=1, feedback=None):
    return GenerateSQLRequest(
        request_id,
        model_version,
        "sqlite",
        question,
        SchemaResource.tables(),
        list(SchemaResource.rules),
        attempt=attempt,
        feedback=feedback,
    )


def _make_response(request_id="req-mw", model_version="test", sql="SELECT COUNT(*) FROM orders", source="openai"):
    return GenerateSQLResponse(request_id, model_version, sql, "stop", source)


def _dual_conversations(
    case: SessionCase,
    main_responses,
    local_responses,
    *,
    clock=None,
    request_timeout=None,
):
    main_queue = list(main_responses)
    local_queue = list(local_responses)

    def main_handler(req):
        item = main_queue.pop(0)
        if callable(item):
            item = item(req)
        if isinstance(item, int):
            return httpx.Response(item, text="upstream-error")
        return httpx.Response(200, json=item)

    def local_handler(req):
        item = local_queue.pop(0)
        if callable(item):
            item = item(req)
        return httpx.Response(200, json=item)

    env = dict(
        OPENAI_MODEL="main-test-v1",
        OPENAI_BASE_URL="https://test.invalid/v1",
        OPENAI_API_KEY="sk-test-dummy-key",
    )
    with patch.dict("os.environ", env, clear=True):
        main = MainClient(case.path.parent / ".env", httpx.MockTransport(main_handler))
    local = ChatClient("local", "sql-test-v1", "http://127.0.0.1:8000/v1", "", httpx.MockTransport(local_handler))
    return Conversations(local, case.path, lambda: main, clock=clock, request_timeout=request_timeout)


def _tool_call(cid: str, name: str, args: dict):
    return dict(
        type="function",
        id=cid,
        function=dict(name=name, arguments=json.dumps(args)),
    )


class TestOnionOrderAndActionHooks(SessionCase):
    """6.1 洋葱顺序、新旧动作钩子兼容、双月兜底 SQL 与 MainAgent 工具守卫。"""

    def test_pipeline_strict_priority_onion_order(self):
        events: list[tuple[str, int]] = []

        def _attach_recording(base_cls, label_priority):
            class RecordingGuard(base_cls):
                @contextmanager
                def around(self, context, stage, **meta):
                    events.append(("around_enter", self.priority))
                    with super().around(context, stage, **meta) as rec:
                        yield rec
                    events.append(("around_exit", self.priority))

                def before(self, context, request):
                    events.append(("before", self.priority))
                    return super().before(context, request)

                def after(self, context, response):
                    events.append(("after", self.priority))
                    return super().after(context, response)

                def before_action(self, context, action, payload):
                    events.append(("before_action", self.priority))
                    return super().before_action(context, action, payload)

                def after_action(self, context, action, output):
                    events.append(("after_action", self.priority))
                    return super().after_action(context, action, output)

            assert RecordingGuard.priority == label_priority
            return RecordingGuard

        tracer = Tracer("openai")
        tracing = _attach_recording(TracingMiddleware, 10)(tracer)
        budget = _attach_recording(BudgetGuardMiddleware, 20)()
        contract = _attach_recording(ContractGuardMiddleware, 30)()
        perm = _attach_recording(PermissionGuardMiddleware, 40)()
        loop = _attach_recording(LoopGuardMiddleware, 50)()
        custom = _attach_recording(AgentMiddleware, 60)()

        # 刻意乱序传入，验证管道按 priority 稳定排序为 10 -> 20 -> 30 -> 40 -> 50 -> 60。
        pipeline = MiddlewarePipeline([loop, perm, custom, contract, budget, tracing])
        self.assertEqual([m.priority for m in pipeline.middlewares], [10, 20, 30, 40, 50, 60])

        ctx = AgentContext("conv-onion", "req-mw", "test", source="openai")
        req = _make_request()
        resp = _make_response()
        call = ActionCall("sql", resp.sql, stage="EXECUTE", attempt=1, candidate_id="req-mw#a1")

        with pipeline.around(ctx, "request", agent="AgentTeam"):
            pipeline.before(ctx, req)
            pipeline.after(ctx, resp)
            pipeline.run_action(ctx, call, lambda: "ok")

        self.assertEqual(
            events,
            [
                ("around_enter", 10),
                ("around_enter", 20),
                ("around_enter", 30),
                ("around_enter", 40),
                ("around_enter", 50),
                ("around_enter", 60),
                ("before", 10),
                ("before", 20),
                ("before", 30),
                ("before", 40),
                ("before", 50),
                ("before", 60),
                ("after", 60),
                ("after", 50),
                ("after", 40),
                ("after", 30),
                ("after", 20),
                ("after", 10),
                ("before_action", 10),
                ("before_action", 20),
                ("before_action", 30),
                ("before_action", 40),
                ("before_action", 50),
                ("before_action", 60),
                ("after_action", 60),
                ("after_action", 50),
                ("after_action", 40),
                ("after_action", 30),
                ("after_action", 20),
                ("after_action", 10),
                ("around_exit", 60),
                ("around_exit", 50),
                ("around_exit", 40),
                ("around_exit", 30),
                ("around_exit", 20),
                ("around_exit", 10),
            ],
        )

    def test_new_two_arg_and_legacy_three_arg_action_hooks_compatible(self):
        new_records = []
        old_records = []

        class NewStyleMiddleware(AgentMiddleware):
            priority = 60

            def before_action(self, context, call: ActionCall):
                new_records.append(("before", call))

            def after_action(self, context, call: ActionCall):
                new_records.append(("after", call))

        class LegacyStyleMiddleware(AgentMiddleware):
            priority = 61

            def before_action(self, context, action, payload):
                old_records.append(("before", action, payload))

            def after_action(self, context, action, output):
                old_records.append(("after", action, output))

        pipeline = MiddlewarePipeline([NewStyleMiddleware(), LegacyStyleMiddleware()])
        ctx = AgentContext("c-hook", "r-hook", "test")
        call = ActionCall(
            name="sql",
            payload="SELECT COUNT(*) FROM orders",
            stage="EXECUTE",
            attempt=2,
            candidate_id="r-hook#a2",
        )
        result = pipeline.run_action(ctx, call, lambda: {"rows": [[3]]})
        self.assertEqual(result, {"rows": [[3]]})

        self.assertEqual(len(new_records), 2)
        for kind, seen_call in new_records:
            self.assertEqual(seen_call.name, "sql")
            self.assertEqual(seen_call.payload, "SELECT COUNT(*) FROM orders")
            self.assertEqual(seen_call.stage, "EXECUTE")
            self.assertEqual(seen_call.attempt, 2)
            self.assertEqual(seen_call.candidate_id, "r-hook#a2")
        self.assertEqual([k for k, _ in new_records], ["before", "after"])

        self.assertEqual(
            old_records,
            [
                ("before", "sql", "SELECT COUNT(*) FROM orders"),
                ("after", "sql", {"rows": [[3]]}),
            ],
        )

    def test_monthly_fallback_sql_goes_through_pipeline_guards(self):
        action_events = []

        class ActionSpy(AgentMiddleware):
            priority = 60

            def before_action(self, context, call: ActionCall):
                action_events.append(("before_action", call.name, call.payload))

            def after_action(self, context, call: ActionCall):
                action_events.append(("after_action", call.name))

        memory = AgentMemory()
        tracer = Tracer("openai")
        ctx = AgentContext("conv-monthly", "req-monthly", "test", source="openai")
        agent = SQLAnalystAgent().bind(
            ctx,
            memory,
            ScriptedClient("SELECT 1"),
            SQLAction(self.db, memory),
            RenderAction(),
            TracingMiddleware(tracer),
            ActionSpy(),
        ).build()

        state = RunState()
        agent.team.state = state
        agent.team._bind_actions()
        plan = ClarifyResult("2025-04", "2025-03", "百分比")
        with agent.team.span("monthly", agent="AgentTeam"):
            reply = agent.team.compare_monthly(plan, None)
        self.assertIn("2025-04", reply)
        self.assertIn("2025-03", reply)
        self.assertEqual(len(action_events), 6)
        self.assertEqual(action_events[0][0], "before_action")
        self.assertEqual(action_events[0][1], "sql")
        self.assertIn("FROM orders", action_events[0][2].sql)
        self.assertEqual(action_events[1], ("after_action", "sql"))

        self.assertEqual([e[:2] for e in action_events[2:]], [
            ("before_action", "monthly"), ("after_action", "monthly"),
            ("before_action", "render"), ("after_action", "render"),
        ])

        # 总预算耗尽时，双月兜底 SQL 同样被 BudgetGuardMiddleware 拦截，不触达数据库。
        clock = FakeClock(100.0)
        spy_db = SpyResource(self.db)
        expired_ctx = AgentContext(
            "conv-monthly-exp",
            "req-monthly-exp",
            "test",
            source="openai",
            deadline=100.0,
        )
        expired_agent = SQLAnalystAgent().bind(
            expired_ctx,
            AgentMemory(),
            ScriptedClient("SELECT 1"),
            SQLAction(spy_db, AgentMemory()),
            RenderAction(),
            TracingMiddleware(Tracer("openai")),
            BudgetGuardMiddleware(clock=clock),
        ).build()
        expired_state = RunState()
        expired_agent.team.state = expired_state
        expired_agent.team.clock = clock
        expired_agent.team._bind_actions()
        with self.assertRaises(TimeoutError):
            expired_agent.team.compare_monthly(plan, None)
        self.assertEqual(spy_db.calls, 0)

    def test_main_agent_tools_guarded_by_middleware_pipeline_and_budget(self):
        # 1) tool.query_sales 超过 4 次时被 BudgetGuard / 编排层拦截并标记 BUDGET_EXHAUSTED。
        # MainClient 单次响应协议上限为 4 个 tool_calls，这里首轮执行 4 次后进入次轮触发预算上限。
        main_responses = [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            _tool_call(f"c{i}", "query_sales", {"question": f"指标 {i}"})
                            for i in range(1, 5)
                        ],
                    },
                }],
            },
        ]
        local_four = [
            {"choices": [{"finish_reason": "stop", "message": {"content": "SELECT COUNT(*) FROM orders"}}]}
            for _ in range(4)
        ]
        chats = _dual_conversations(self, main_responses, local_four)
        res = chats.ask("", "查五项指标", True)
        self.assertIn("上限", res["reply"])
        session, _ = chats.sessions[res["session"]]
        root = session.tracer.spans[-1]
        self.assertEqual(root["error_code"], "BUDGET_EXHAUSTED")
        self.assertEqual(root["stop_reason"], "BUDGET_EXHAUSTED")

        # 2) tool.compare_months 与 tool.plan_monthly 均经过 pipeline.run_action 守卫。
        compare_calls = [
            _tool_call("cm1", "compare_months", {"target": "2025-04", "baseline": "2025-03"})
        ]
        compare_main = [{
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": None, "tool_calls": compare_calls},
            }],
        }]
        compare_local = [{
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "SELECT '2025-03',13500,2,15000,1500 UNION ALL SELECT '2025-04',7000,1,7000,0"},
            }],
        }]
        chats_cm = _dual_conversations(self, compare_main, compare_local)
        orig_run_action = MiddlewarePipeline.run_action
        seen_actions = []

        def spy_run_action(pipeline_self, context, call, runner, *, on_denied=None):
            seen_actions.append(call.name)
            return orig_run_action(pipeline_self, context, call, runner, on_denied=on_denied)

        with patch.object(MiddlewarePipeline, "run_action", spy_run_action):
            res_cm = chats_cm.ask("", "比较2025年4月和3月净销售额", True)
            self.assertIn("2025-04", res_cm["reply"])

            plan_main = [
                {
                    "choices": [{
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                _tool_call("p1", "plan_monthly", {"start": "2025-03", "end": "2025-04", "steps": ["orders"]})
                            ],
                        },
                    }],
                },
            ]
            plan_local = [{
                "choices": [{
                    "finish_reason": "stop",
                    "message": {"content": "SELECT '2025-03',2 UNION ALL SELECT '2025-04',1"},
                }],
            }]
            chats_plan = _dual_conversations(self, plan_main, plan_local)
            res_plan = chats_plan.ask("", "分析3月到4月订单数", True)
            self.assertIn("2025-03 至 2025-04", res_plan["reply"])

        self.assertIn("tool.compare_months", seen_actions)
        self.assertIn("tool.plan_monthly", seen_actions)
        self.assertIn("tool.query_sales", seen_actions)

        # 3) 直接验证 BudgetGuardMiddleware(max_tool_calls=4) 在第 5 次 tool.* 调用时抛 BudgetExhaustedError。
        guard = BudgetGuardMiddleware(max_tool_calls=4)
        pipeline = MiddlewarePipeline([guard])
        ctx = AgentContext("c-bud", "r-bud", "test")
        for i in range(4):
            pipeline.run_action(ctx, ActionCall("tool.query_sales", f"q{i}"), lambda: "ok")
        with self.assertRaises(BudgetExhaustedError) as cm:
            pipeline.run_action(ctx, ActionCall("tool.query_sales", "q4"), lambda: "should-not-run")
        self.assertEqual(cm.exception.code, "BUDGET_EXHAUSTED")


class TestErrorClassificationAndSingleSource(SessionCase):
    """6.2 异常分类单一源、嵌套 Span 去重、最高优先级不可降级与跨 Agent 一致性。"""

    def test_structured_errors_classified_by_code_not_message(self):
        b_err = BudgetExhaustedError("自定义的中文预算不足提示文案")
        c_err = ContractViolationError("TRUNCATED", "模型输出被截断了")
        l_err = LoopDetectedError("检测到模型在原地打转")

        self.assertIsInstance(b_err, ValueError)
        self.assertIsInstance(c_err, ValueError)
        self.assertIsInstance(l_err, RuntimeError)

        self.assertEqual(classify_error(b_err).code, "BUDGET_EXHAUSTED")
        self.assertEqual(classify_error(c_err).code, "TRUNCATED")
        self.assertEqual(classify_error(l_err).code, "REPEATED_ERROR")

        # 未注册错误码必须拒绝构造。
        with self.assertRaises(ValueError):
            ContractViolationError("NOT_A_REAL_CODE", "invalid")

    def test_nested_span_calls_on_error_strictly_once_with_same_code(self):
        on_error_calls = []

        class CustomCodeMiddleware(AgentMiddleware):
            priority = 60

            def on_error(self, context, stage, exc):
                on_error_calls.append((stage, type(exc).__name__))
                return "MODEL_MISMATCH"

        memory = AgentMemory()
        tracer = Tracer("openai")
        ctx = AgentContext("conv-once", "req-once", "test", source="openai")
        agent = SQLAnalystAgent().bind(
            ctx,
            memory,
            ScriptedClient("SELECT 1"),
            SQLAction(self.db, memory),
            RenderAction(),
            TracingMiddleware(tracer),
            CustomCodeMiddleware(),
        ).build()
        team = agent.team
        team.state = RunState()

        boom = ValueError("任意未知业务错误")
        with self.assertRaises(ValueError):
            with team.span("request", agent="AgentTeam"):
                with team.span("attempt", agent="AgentTeam"):
                    with team.span("llm.generate", agent="SQLAnalystAgent"):
                        raise boom

        self.assertEqual(len(on_error_calls), 1)
        # 内外层 span 拿到的 error_code 必须完全一致。
        codes_by_stage = {s["stage"]: s["error_code"] for s in tracer.spans}
        self.assertEqual(codes_by_stage["llm.generate"], "MODEL_MISMATCH")
        self.assertEqual(codes_by_stage["attempt"], "MODEL_MISMATCH")
        self.assertEqual(codes_by_stage["request"], "MODEL_MISMATCH")

    def test_timeout_and_denied_cannot_be_downgraded_by_middleware(self):
        class DowngradeMiddleware(AgentMiddleware):
            priority = 60

            def on_error(self, context, stage, exc):
                return "SQL_ERROR"

        pipeline = MiddlewarePipeline([DowngradeMiddleware()])
        ctx = AgentContext("c-prio", "r-prio", "test")

        d_timeout = pipeline.classify_error(ctx, "llm.generate", TimeoutError("timed out"))
        self.assertEqual(d_timeout.code, "TIMEOUT")
        self.assertEqual(d_timeout.status, "failed")

        d_denied = pipeline.classify_error(ctx, "sql.execute", QueryDenied("denied"))
        self.assertEqual(d_denied.code, "DENIED")
        self.assertEqual(d_denied.status, "denied")

    def test_consistent_error_code_and_stop_reason_across_team_main_planner(self):
        # 1) AgentTeam: DENIED
        session = ChatSession(ScriptedClient('SELECT * FROM "users_secret"'), self.db, max_attempts=3)
        with self.assertRaises(QueryDenied):
            session.ask("查询订单")
        self.assertEqual(session.last_state.stop_reason, "DENIED")
        self.assertEqual(session.tracer.spans[-1]["error_code"], "DENIED")
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "DENIED")

        # 2) AgentTeam: TIMEOUT
        clock = FakeClock(10.0)

        class SlowClient(ScriptedClient):
            def generate(self, request):
                clock.advance(10.0)
                return super().generate(request)

        session_to = ChatSession(SlowClient("SELECT COUNT(*) FROM orders"), self.db, request_timeout=5.0, clock=clock)
        with self.assertRaises(TimeoutError):
            session_to.ask("订单数")
        self.assertEqual(session_to.last_state.stop_reason, "TIMEOUT")
        self.assertEqual(session_to.tracer.spans[-1]["error_code"], "TIMEOUT")
        self.assertEqual(session_to.tracer.spans[-1]["stop_reason"], "TIMEOUT")

        # 3) MainAgent: MODEL_MISMATCH（模拟客户端返回不同模型名）
        mismatch_resp = {
            "model": "wrong-model-v99",
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}],
        }
        chats_mm = _dual_conversations(self, [mismatch_resp], [])
        res_mm = chats_mm.ask("", "你好", True)
        self.assertTrue(res_mm["reply"])
        session_mm, _ = chats_mm.sessions[res_mm["session"]]
        root_mm = session_mm.tracer.spans[-1]
        self.assertEqual(root_mm["error_code"], "MODEL_MISMATCH")
        self.assertEqual(root_mm["stop_reason"], "MODEL_MISMATCH")

        # 4) PlannerAgent: MODEL_MISMATCH（通过 replan 触发）
        class MismatchPlannerClient:
            provider = "openai"
            model = "wrong-planner-model"
            prompt_version = "main-v1"

            def complete(self, messages, **kwargs):
                return {"content": "RANGE"}, []

        tracer_p = Tracer("openai")
        ctx_p = AgentContext("c-plan", "r-plan", "expected-model", source="openai", prompt_version="planner-v1")
        fake_tool = type("FakeTool", (), {"session": type("S", (), {"tracer": tracer_p, "clock": FakeClock()})()})()
        planner = PlannerAgent(
            MismatchPlannerClient(),
            fake_tool,
            lambda *_: None,
            [{"reason": "INVALID_ROWS"}],
            context=ctx_p,
            client_prompt="main-v1",
        )
        with self.assertRaises(ContractViolationError) as cm:
            planner.replan("orders", ["2025-03", "2025-04"])
        self.assertEqual(cm.exception.code, "MODEL_MISMATCH")
        replan_spans = [s for s in tracer_p.spans if s["stage"] == "planner.replan"]
        self.assertEqual(len(replan_spans), 1)
        self.assertEqual(replan_spans[0]["error_code"], "MODEL_MISMATCH")


class TestPermissionPrecheckAndDefenseInDepth(SessionCase):
    """6.3 SQL 词法预检绕过封堵、合法 SQL 放行、SQLite 兜底与未授权动作拒绝。"""

    def test_bypass_queries_rejected_at_precheck_with_zero_resource_calls(self):
        spy_db = SpyResource(self.db)
        bypass_cases = [
            ('SELECT * FROM "users_secret"', ("users_secret",)),
            ("SELECT * FROM `users_secret`", ("users_secret",)),
            ("SELECT * FROM [users_secret]", ("users_secret",)),
            ("SELECT * FROM orders o, users_secret u", ("users_secret",)),
            ("SELECT * FROM orders o LEFT JOIN refunds r ON o.id = r.order_id, users_secret u", ("users_secret",)),
            ("SELECT * FROM temp.orders", ("temp",)),
            ("SELECT randomblob(1000)", ("randomblob",)),
            ("SELECT sqlite_version()", ("sqlite_version",)),
            ("SELECT load_extension('x')", ("load_extension",)),
            ("SELECT secret_fn_name(1) FROM orders", ("secret_fn_name",)),
            ("PRAGMA table_info(orders)", ("PRAGMA", "table_info")),
            ("EXPLAIN SELECT 1", ("EXPLAIN",)),
            ("SELECT 1; SELECT 2", ("SELECT 2",)),
            ("WITH x AS (SELECT 1) DELETE FROM orders", ("DELETE",)),
        ]
        for sql, forbidden_tokens in bypass_cases:
            with self.subTest(sql=sql):
                session = ChatSession(ScriptedClient(sql), spy_db, max_attempts=3)
                with self.assertRaises(QueryDenied) as cm:
                    session.ask("查询")
                msg = str(cm.exception)
                for tok in forbidden_tokens:
                    self.assertNotIn(tok, msg)
                self.assertEqual(session.last_state.stop_reason, "DENIED")
        self.assertEqual(spy_db.calls, 0)
        self.assertEqual(self.db.executions, 0)

    def test_valid_sql_passes_precheck_and_executes(self):
        valid_queries = (
            "SELECT 'DELETE FROM orders'",
            "WITH t(a) AS (SELECT id FROM orders) SELECT row_number() OVER (ORDER BY a) FROM t",
            "SELECT COUNT(*) FROM orders a, orders b",
            (
                "SELECT CAST(SUM(COALESCE(o.paid_cents, 0)) AS INTEGER) "
                "FROM main.orders o LEFT JOIN refunds r "
                "ON o.id = r.order_id AND COALESCE(r.cents, 0) >= 0"
            ),
        )
        for sql in valid_queries:
            with self.subTest(sql=sql):
                precheck_sql(sql)
                res = self.db.execute(sql)
                self.assertGreaterEqual(len(res.rows), 1)

    def test_direct_sqlite_resource_fallback_blocks_unauthorized_and_preserves_data(self):
        direct_denied = (
            "SELECT * FROM users_secret",
            "DELETE FROM orders",
            "SELECT load_extension('x')",
        )
        for sql in direct_denied:
            with self.subTest(sql=sql), self.assertRaises(QueryDenied):
                self.db.execute(sql)
        self.assertEqual(self.db.executions, 0)

        # 确认底层表数据未被修改。
        conn = sqlite3.connect(self.path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 3)

    def test_unauthorized_action_names_denied_without_running_target(self):
        pipeline = MiddlewarePipeline.with_defaults()
        ctx = AgentContext("c-act", "r-act", "test")
        ran = False

        def target():
            nonlocal ran
            ran = True
            return "bad"

        for action_name in ("shell", "tool.run_sql"):
            with self.subTest(action=action_name), self.assertRaises(QueryDenied):
                pipeline.run_action(ctx, ActionCall(action_name, "payload"), target)
        self.assertFalse(ran)


class TestLoopCircuitBreakerAndBudgetConsistency(SessionCase):
    """6.4 循环熔断与预算配额一致性。"""

    def test_loop_guard_stops_repeated_sql_error_without_extra_model_call(self):
        bad_sql = "SELECT missing_col FROM orders"
        client = ScriptedClient(bad_sql, bad_sql, "SELECT COUNT(*) FROM orders")
        session = ChatSession(client, self.db, max_attempts=3)
        with self.assertRaises(LoopDetectedError) as cm:
            session.ask("订单数")
        self.assertEqual(cm.exception.code, "REPEATED_ERROR")
        self.assertEqual(session.last_state.stop_reason, "REPEATED_ERROR")
        # 第 2 次返回完全相同的 (sql, UNKNOWN_COLUMN) 后立即熔断，不发起第 3 次模型调用。
        self.assertEqual(session.last_state.llm_calls, 2)
        self.assertEqual(len(client.requests), 2)

    def test_loop_guard_blocks_duplicate_main_agent_query_sales(self):
        dup_question = "统计2025年3月订单数"
        main_responses = [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            _tool_call("c1", "query_sales", {"question": dup_question}),
                            _tool_call("c2", "query_sales", {"question": dup_question}),
                        ],
                    },
                }],
            },
        ]
        local_responses = [
            {"choices": [{"finish_reason": "stop", "message": {"content": "SELECT COUNT(*) FROM orders"}}]},
        ]
        chats = _dual_conversations(self, main_responses, local_responses)
        res = chats.ask("", "重复查询测试", True)
        # 第一次正常派发 SalesTool，第二次被 LoopGuardMiddleware 拦截不派发。
        self.assertEqual(len(res["tools"]), 1)
        session, _ = chats.sessions[res["session"]]
        root = session.tracer.spans[-1]
        self.assertEqual(root["error_code"], "REPEATED_ERROR")
        self.assertEqual(root["stop_reason"], "REPEATED_ERROR")

    def test_budget_guard_blocks_timed_out_verify_without_deducting_policy_quota(self):
        clock = FakeClock(10.0)
        spy_db = SpyResource(self.db, on_execute=lambda sql, t: clock.advance(4.5))
        policy = Policy.batch("I", {"item-1": 0.9, "item-2": 0.1, "item-3": 0.1, "item-4": 0.1})

        class StepClient(ScriptedClient):
            def generate(self, request):
                clock.advance(1.0)
                return super().generate(request)

        session = ChatSession(
            StepClient(BAD, GOOD),
            spy_db,
            max_attempts=3,
            policy=policy,
            request_timeout=5.0,
            clock=clock,
        )
        with self.assertRaises(TimeoutError):
            session.ask(QUESTION, item_id="item-1")
        self.assertEqual(policy.used, set())
        self.assertEqual(session.last_state.probe_calls, 0)
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")


if __name__ == "__main__":
    unittest.main()
