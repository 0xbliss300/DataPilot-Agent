"""Tests for core framework: Context, RunState, Middleware, shared deadline, and Tracer."""

import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.agents.sql_analyst import SQLAnalystAgent
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import (
    AgentMiddleware,
    BudgetGuardMiddleware,
    PermissionGuardMiddleware,
    TracingMiddleware,
)
from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.llm.contracts import GenerateSQLResponse
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.llm.mock_client import DEMO, MockLLMClient
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.base import QueryDenied
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize
from datapilot_agent.tracer.tracer import Tracer
from datapilot_agent.verification.policy import Policy
from datapilot_agent.web import Conversations
from tests.test_team import ScriptedClient, SessionCase
from tests.test_verification import BAD, GOOD, QUESTION


class FakeClock:
    """可控单调时钟，用于精确模拟首轮或阶段内时间预算消耗。"""

    def __init__(self, initial: float = 100.0):
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SpyResource:
    """包装真实 SQLiteResource，独立统计资源入口调用次数与收到的超时上限。"""

    def __init__(self, inner: SQLiteResource, *, on_execute=None):
        self.info = inner.info
        self.inner = inner
        self.timeout_seconds = inner.timeout_seconds
        self.max_rows = inner.max_rows
        self.calls = 0
        self.timeouts = []
        self.on_execute = on_execute

    @property
    def policy(self):
        return self.inner.policy

    @property
    def schema(self):
        return self.inner.schema

    def context_snapshot_id(self):
        return self.inner.context_snapshot_id()

    @property
    def executions(self):
        return self.inner.executions

    def execute(self, sql, *, timeout_seconds, max_rows):
        self.calls += 1
        self.timeouts.append(timeout_seconds)
        if self.on_execute:
            self.on_execute(sql, timeout_seconds)
        return self.inner.execute(sql, timeout_seconds=timeout_seconds, max_rows=max_rows)


class HookRecorder(AgentMiddleware):
    """记录中间件全生命周期钩子顺序与异常分类回调。"""

    def __init__(self):
        self.events = []

    def before(self, context, request):
        self.events.append(("before", request.attempt))

    def after(self, context, response):
        self.events.append(("after", response.finish_reason))

    def before_action(self, context, action, payload):
        self.events.append(("before_action", action))

    def after_action(self, context, action, output):
        self.events.append(("after_action", action))

    def on_error(self, context, stage, exc):
        self.events.append(("on_error", stage, type(exc).__name__))
        return None


class TestCoreFrameworkImports(unittest.TestCase):
    def test_core_modules_importable(self) -> None:
        for mod in (
            "datapilot_agent.core.context",
            "datapilot_agent.core.state",
            "datapilot_agent.core.message",
            "datapilot_agent.core.middleware",
            "datapilot_agent.core.agent",
            "datapilot_agent.core.base_agent",
            "datapilot_agent.core.agent_types",
            "datapilot_agent.core.agent_runtime",
            "datapilot_agent.core.workflow",
            "datapilot_agent.core.team",
            "datapilot_agent.memory.session_memory",
            "datapilot_agent.tracer.tracer",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))


class TestSQLAgentAssembly(SessionCase):
    def test_submit_rejects_request_before_assembly(self):
        from types import SimpleNamespace

        session = self.session()
        request = SimpleNamespace(request_id="r", model_version="test", dialect=DEMO.dialect)
        with self.assertRaises(TypeError):
            session.submit(request)
        self.assertIsNone(session.last_state)
        self.assertFalse(session.client.requests)
        self.assertEqual(self.db.executions, 0)

    def test_candidate_cannot_replace_model_sql(self):
        from datapilot_agent.action.payloads import SQLInput

        memory = AgentMemory()
        ctx = AgentContext("conv", DEMO.request_id, "mock")
        action = SQLAction(self.db, memory)
        agent = SQLAnalystAgent().bind(ctx, memory, MockLLMClient(), action, RenderAction()).build()

        def substitute(response, *, runtime):
            return runtime.execute_action(action, SQLInput("SELECT 1", runtime.candidate_id))

        with patch.object(agent, "act", side_effect=substitute), self.assertRaises(QueryDenied):
            agent.receive(DEMO)
        self.assertEqual(self.db.executions, 0)
        self.assertFalse(memory.results)

    def test_build_and_candidate_scope(self):
        from dataclasses import replace
        from datapilot_agent.core.agent_types import AgentLifecycle
        from datapilot_agent.core.errors import AgentBindingError, AgentLifecycleError
        from datapilot_agent.core.team import SQLWorkflowConfig

        memory = AgentMemory()
        ctx = AgentContext("conv", DEMO.request_id, "mock")
        action = SQLAction(self.db, memory)
        agent = SQLAnalystAgent().bind(ctx, memory, MockLLMClient(), action, RenderAction(),
                                       workflow_config=SQLWorkflowConfig(release_execution=True)).build()
        self.assertIs(agent.workflow, agent.team)
        with self.assertRaises(AgentBindingError):
            agent.receive(replace(DEMO, request_id="other", question="那4月呢"))
        self.assertFalse(memory.history)
        with patch.object(agent, "act", wraps=agent.act) as act:
            self.assertIn("13500", agent.generate_reply(DEMO).content)
        runtime = act.call_args.kwargs["runtime"]
        self.assertEqual((runtime.attempt, runtime.candidate_id), (1, DEMO.request_id + "#a1"))
        with self.assertRaises(AgentLifecycleError):
            runtime.execute_action(action, None)
        self.assertEqual(agent.lifecycle, AgentLifecycle.BUILT)
        self.assertEqual(self.db.executions, 1)
        self.assertFalse(memory.results)

    def test_invalid_sql_assembly(self):
        from datapilot_agent.core.errors import AgentBindingError, AgentConfigurationError
        from datapilot_agent.core.team import SQLWorkflowConfig

        memory = AgentMemory()
        ctx = AgentContext("conv", DEMO.request_id, "mock")
        action = SQLAction(self.db, memory)
        client = MockLLMClient()
        for args in ((None, action, RenderAction()), (client, RenderAction(), RenderAction()),
                     (client, action, None)):
            with self.assertRaises(AgentBindingError):
                SQLAnalystAgent().bind(ctx, memory, *args).build()
        with self.assertRaises(AgentConfigurationError):
            SQLAnalystAgent().bind(ctx, memory, client, action, RenderAction(),
                                   workflow_config=SQLWorkflowConfig(policy=Policy("H"))).build()
        client.requires_timeout = True
        with self.assertRaises(AgentBindingError):
            SQLAnalystAgent().bind(ctx, memory, client, action, RenderAction()).build()
        self.assertEqual(self.db.executions, 0)

    def test_non_sql_response_rejected_in_sql_workflow(self):
        from types import SimpleNamespace
        from datapilot_agent.core.errors import ContractViolationError

        session = self.session()
        response = SimpleNamespace(request_id="r", model_version="test", source="openai",
                                   finish_reason="stop", content="no query")
        with patch.object(session.client, "generate", return_value=response):
            with self.assertRaises(ContractViolationError):
                session.ask("订单数", context=session.root_context(request_id="r"))
        self.assertEqual(self.db.executions, 0)
        self.assertFalse(session.memory.results)


class TestContextAndMiddlewareP0(SessionCase):
    def test_context_validation_and_stage_timeout(self):
        clock = FakeClock(50.0)
        ctx = AgentContext(
            "conv-1",
            "req-1",
            "grpo-v1",
            max_attempts=3,
            source="local",
            prompt_version="sql-local-v1",
            strategy="I",
            risk_threshold=0.5,
            sql_timeout=2.0,
            max_rows=100,
            llm_timeout=30.0,
            deadline=55.0,
        )
        self.assertEqual(ctx.provider, "local")
        self.assertEqual(ctx.dialect, "sqlite")
        # 剩余 5 秒时，SQL 上限取 2 秒，LLM 上限取剩余 5 秒。
        self.assertEqual(ctx.stage_timeout(ctx.sql_timeout, now=clock()), 2.0)
        self.assertEqual(ctx.stage_timeout(ctx.llm_timeout, now=clock()), 5.0)
        clock.advance(4.2)
        self.assertAlmostEqual(ctx.stage_timeout(ctx.sql_timeout, now=clock()), 0.8, places=6)
        clock.advance(0.8)
        with self.assertRaises(TimeoutError):
            ctx.stage_timeout(ctx.sql_timeout, now=clock())

        for bad in (
            dict(max_attempts=4),
            dict(dialect="mysql"),
            dict(strategy="X"),
            dict(risk_threshold=1.5),
            dict(sql_timeout=0),
            dict(max_rows=0),
            dict(prompt_version=""),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                AgentContext("c", "r", "m", **bad)

    def test_deadline_exhausted_in_first_llm_stops_sql_probe_and_retry(self):
        clock = FakeClock(10.0)
        spy_db = SpyResource(self.db)

        class SlowFirstClient(ScriptedClient):
            def generate(self, request):
                res = super().generate(request)
                # 模拟首轮模型生成耗时超过总时间预算。
                clock.advance(6.0)
                return res

        session = ChatSession(
            SlowFirstClient(BAD, GOOD),
            spy_db,
            max_attempts=3,
            policy=Policy("I"),
            request_timeout=5.0,
            clock=clock,
        )
        with self.assertRaises(TimeoutError):
            session.ask(QUESTION)

        self.assertEqual(session.last_state.llm_calls, 1)
        self.assertEqual(session.last_state.sql_executions, 0)
        self.assertEqual(session.last_state.probe_calls, 0)
        self.assertEqual(spy_db.calls, 0)
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")
        self.assertEqual(session.last_state.candidate_id, f"{session.client.requests[0].request_id}#a1")
        root = session.tracer.spans[-1]
        self.assertEqual(root["status"], "failed")
        self.assertEqual(root["error_code"], "TIMEOUT")
        self.assertEqual(root["stop_reason"], "TIMEOUT")

    def test_deadline_exhausted_after_sql_skips_probe_and_keeps_policy_quota(self):
        clock = FakeClock(10.0)
        # 首轮 SQL 执行耗时把总预算耗尽，后续探针不得启动且不能扣减批次配额。
        spy_db = SpyResource(self.db, on_execute=lambda sql, t: clock.advance(4.5))
        policy = Policy.batch("I", {"item-1": 0.9, "item-2": 0.1, "item-3": 0.1, "item-4": 0.1})
        self.assertEqual(policy.selected, frozenset({"item-1"}))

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

        self.assertEqual(session.last_state.llm_calls, 1)
        self.assertEqual(session.last_state.sql_executions, 1)
        self.assertEqual(session.last_state.probe_calls, 0)
        self.assertEqual(spy_db.calls, 1)
        # LLM 用去 1.0s 后剩余 4.0s，SQL 阶段取 min(sql_timeout=2.0, remaining=4.0) == 2.0。
        self.assertEqual(spy_db.timeouts, [2.0])
        self.assertEqual(policy.used, set())
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")

    def test_deadline_exhausted_before_retry_blocks_second_generation(self):
        clock = FakeClock(10.0)
        spy_db = SpyResource(self.db, on_execute=lambda sql, t: clock.advance(5.0))
        session = ChatSession(
            ScriptedClient("SELECT missing FROM orders", "SELECT COUNT(*) FROM orders"),
            spy_db,
            max_attempts=3,
            request_timeout=4.0,
            clock=clock,
        )
        with self.assertRaises(TimeoutError):
            session.ask("订单数")

        self.assertEqual(session.last_state.llm_calls, 1)
        self.assertEqual(session.last_state.sql_executions, 1)
        self.assertEqual(session.last_state.probe_calls, 0)
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")
        self.assertEqual(len(session.client.requests), 1)

    def test_stage_timeout_caps_remaining_time(self):
        clock = FakeClock(100.0)
        spy_db = SpyResource(self.db)

        class HalfSecondClient(ScriptedClient):
            def generate(self, request):
                clock.advance(0.5)
                return super().generate(request)

        session = ChatSession(
            HalfSecondClient("SELECT COUNT(*) FROM orders"),
            spy_db,
            request_timeout=1.2,
            clock=clock,
        )
        self.assertIn("| 3 |", session.ask("订单数"))
        # LLM 用去 0.5s 后总预算剩余 0.7s 小于 sql_timeout 2.0s，实际传给资源层 0.7s。
        self.assertEqual(len(spy_db.timeouts), 1)
        self.assertAlmostEqual(spy_db.timeouts[0], 0.7, places=6)

    def test_permission_precheck_zero_resource_calls_and_db_fallback(self):
        spy_db = SpyResource(self.db)
        denied_queries = (
            "DELETE FROM orders",
            "SELECT * FROM users_secret",
            "SELECT * FROM sqlite_master",
            "SELECT 1; DELETE FROM orders",
            "WITH x AS (SELECT 1) DELETE FROM orders",
            "/* comment */ DELETE FROM orders",
            "SELECT load_extension('x')",
        )
        for sql in denied_queries:
            with self.subTest(sql=sql):
                session = ChatSession(ScriptedClient(sql), spy_db, max_attempts=3)
                with self.assertRaises(QueryDenied):
                    session.ask("查询")
                self.assertEqual(session.last_state.stop_reason, "DENIED")
                self.assertEqual(session.last_state.sql_executions, 0)
                self.assertEqual(session.tracer.spans[-1]["status"], "denied")
                self.assertEqual(session.tracer.spans[-1]["error_code"], "DENIED")
        # 权限预检拦截时，底层资源入口调用次数严格为 0。
        self.assertEqual(spy_db.calls, 0)
        self.assertEqual(self.db.executions, 0)

        # 绕过中间件直接调用资源时，SQLite 授权回调和只读保护仍生效。
        for sql in denied_queries:
            with self.subTest(direct_sql=sql), self.assertRaises(QueryDenied):
                self.db.execute(sql)
        self.assertEqual(self.db.executions, 0)

        # 未授权动作类型也会在权限预检被拒绝。
        guard = PermissionGuardMiddleware()
        ctx = AgentContext("c1", "r1", "mock")
        with self.assertRaises(QueryDenied):
            guard.before_action(ctx, "shell", "rm -rf /")

    def test_middleware_lifecycle_hooks_and_policy_single_deduction(self):
        recorder = HookRecorder()
        memory = AgentMemory()
        tracer = Tracer("openai")
        policy = Policy.batch("I", {"q1": 0.9, "q2": 0.1, "q3": 0.1, "q4": 0.1})
        context = AgentContext("conv-life", "req-life", "test", max_attempts=3, source="openai", strategy="I")
        client = ScriptedClient(BAD, GOOD)
        agent = SQLAnalystAgent().bind(
            context,
            memory,
            client,
            SQLAction(self.db, memory),
            RenderAction(),
            TracingMiddleware(tracer),
            recorder,
        ).build()
        agent.team.policy = policy
        agent.team.item_id = "q1"

        from datapilot_agent.llm.contracts import GenerateSQLRequest
        from datapilot_agent.resource.schema import SchemaResource

        req = GenerateSQLRequest("req-life", "test", "sqlite", QUESTION, SchemaResource.tables(), list(SchemaResource.rules))
        reply = agent.receive(req)
        self.assertIn("13500", reply.content)
        self.assertEqual(agent.team.state.stage, "DONE")
        self.assertEqual(agent.team.state.candidate_id, "req-life#a2")
        self.assertEqual(agent.team.state.probe_executions, 2)
        self.assertEqual(policy.used, {"q1"})
        self.assertEqual(
            recorder.events,
            [
                ("before_action", "clarify"),
                ("after_action", "clarify"),
                ("before", 1),
                ("after", "stop"),
                ("before_action", "sql"),
                ("after_action", "sql"),
                ("before_action", "verify"),
                ("after_action", "verify"),
                ("before", 2),
                ("after", "stop"),
                ("before_action", "sql"),
                ("after_action", "sql"),
                ("before_action", "render"),
                ("after_action", "render"),
            ],
        )


class TestMainAgentTraceAndSharedDeadlineP0(SessionCase):
    def _make_dual(self, main_responses, local_responses, *, clock=None, request_timeout=None, trace_path=None):
        main_queue = list(main_responses)
        local_queue = list(local_responses)

        def main_handler(req):
            item = main_queue.pop(0)
            if callable(item):
                item = item(req)
            if isinstance(item, int):
                return httpx.Response(item, text="secret-upstream-error")
            return httpx.Response(200, json=item)

        def local_handler(req):
            item = local_queue.pop(0)
            if callable(item):
                item = item(req)
            return httpx.Response(200, json=item)

        env = dict(
            OPENAI_MODEL="main-test-v1",
            OPENAI_BASE_URL="https://test.invalid/v1",
            OPENAI_API_KEY="sk-secret-key-999",
        )
        with patch.dict("os.environ", env, clear=True):
            main = MainClient(self.path.parent / ".env", httpx.MockTransport(main_handler))
        local = ChatClient("local", "sql-test-v1", "http://127.0.0.1:8000/v1", "", httpx.MockTransport(local_handler))
        return Conversations(
            local,
            self.path,
            lambda: main,
            clock=clock,
            request_timeout=request_timeout,
            trace_path=trace_path,
        )

    @staticmethod
    def _tool_call(cid, q):
        return dict(
            type="function",
            id=cid,
            function=dict(name="query_sales", arguments=json.dumps(dict(question=q))),
        )

    def test_two_subqueries_with_revision_cross_turn_and_sanitized_export(self):
        # 第一轮触发两个子查询，第一个发生 1 次 SQL 修订；第二轮触发越权拒绝检查异常终态与跨轮 conv_id。
        main_responses = [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            self._tool_call("c1", "统计总订单数"),
                            self._tool_call("c2", "统计总实付金额"),
                        ],
                    },
                }],
                "usage": {"prompt_tokens": 120, "completion_tokens": 35},
            },
            {
                # 故意不返回 usage，验证追踪日志写 null。
                "choices": [{
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "共 3 单，实付 220 元。"},
                }],
            },
        ]
        local_responses = [
            {
                "choices": [{"finish_reason": "stop", "message": {"content": "SELECT missing_col FROM orders"}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10},
            },
            {
                # 修订轮不返回 usage，验证 input_tokens / output_tokens 为 None。
                "choices": [{"finish_reason": "stop", "message": {"content": "SELECT COUNT(*) FROM orders"}}],
            },
            {
                "choices": [{"finish_reason": "stop", "message": {"content": "SELECT SUM(paid_cents) FROM orders"}}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 12},
            },
        ]

        chats = self._make_dual(main_responses, local_responses)
        turn1 = chats.ask("", "机密营收问题：查订单数和总实付", True)
        self.assertEqual(turn1["main_calls"], 2)
        self.assertEqual(turn1["calls"], 3)
        # 首次生成的未知列在内存库编译阶段拦截，只有两条有效 SQL 访问业务库。
        self.assertEqual(turn1["executions"], 2)
        self.assertIn("220 元", turn1["reply"])

        session, _ = chats.sessions[turn1["session"]]
        turn1_spans = list(session.tracer.spans)
        roots = [s for s in turn1_spans if s["parent_span_id"] is None]
        self.assertEqual(len(roots), 1)
        root1 = roots[0]
        self.assertEqual(root1["stage"], "request")
        self.assertEqual(root1["agent"], "MainAgent")
        self.assertEqual(root1["status"], "success")
        self.assertEqual(root1["conv_id"], session.conv_id)
        self.assertEqual(root1["main_calls"], 2)
        self.assertEqual(root1["tool_calls"], 2)
        self.assertEqual(root1["llm_calls"], 3)
        self.assertEqual(root1["sql_calls"], 2)
        checks = [s for s in turn1_spans if s["stage"] == "sql.validate"]
        self.assertEqual([s.get("error_code") for s in checks], ["UNKNOWN_COLUMN", None, None])
        self.assertEqual(session.tracer.summaries[-1]["schema_error_count"], 1)
        self.assertEqual(root1["stop_reason"], "SUCCESS")

        # 所有 Span 同属一个 trace_id，且父子关系完整闭合。
        self.assertEqual(len({s["trace_id"] for s in turn1_spans}), 1)
        by_id = {s["span_id"]: s for s in turn1_spans}
        for s in turn1_spans:
            if s["parent_span_id"] is not None:
                self.assertIn(s["parent_span_id"], by_id)

        tool_spans = [s for s in turn1_spans if s["stage"] == "tool.query_sales"]
        self.assertEqual(len(tool_spans), 2)
        self.assertTrue(all(s["parent_span_id"] == root1["span_id"] for s in tool_spans))

        sub_requests = [s for s in turn1_spans if s["stage"] == "sql.request"]
        self.assertEqual([s["parent_span_id"] for s in sub_requests], [t["span_id"] for t in tool_spans])

        attempts_sub1 = [s for s in turn1_spans if s["stage"] == "attempt" and s["parent_span_id"] == sub_requests[0]["span_id"]]
        attempts_sub2 = [s for s in turn1_spans if s["stage"] == "attempt" and s["parent_span_id"] == sub_requests[1]["span_id"]]
        self.assertEqual([s["status"] for s in attempts_sub1], ["retry", "success"])
        self.assertEqual([s["status"] for s in attempts_sub2], ["success"])

        main_gens = [s for s in turn1_spans if s["stage"] == "main.generate"]
        self.assertEqual([(s["input_tokens"], s["output_tokens"]) for s in main_gens], [(120, 35), (None, None)])
        self.assertTrue(all(s["prompt_version"] == "main-v1" and s["model_version"] == "main-test-v1" for s in main_gens))

        sql_gens = [s for s in turn1_spans if s["stage"] == "llm.generate"]
        self.assertEqual([(s["input_tokens"], s["output_tokens"]) for s in sql_gens], [(50, 10), (None, None), (60, 12)])
        self.assertTrue(all(s["prompt_version"] == "sql-local-v1" and s["model_version"] == "sql-test-v1" for s in sql_gens))

        # 第二轮在同一会话触发权限拒绝，核对跨轮 conv_id 关联与异常终态。
        turn2 = chats.ask(turn1["session"], "查询用户表", True)
        self.assertEqual(turn2["main_calls"], 0)
        root2 = session.tracer.spans[-1]
        self.assertEqual(root2["stage"], "request")
        self.assertEqual(root2["conv_id"], root1["conv_id"])
        self.assertNotEqual(root2["trace_id"], root1["trace_id"])
        self.assertEqual(root2["status"], "denied")
        self.assertFalse(root2["ok"])
        self.assertEqual(root2["error_code"], "DENIED")

        # 导出脱敏与重复导出不重复，外层 release 后再次导出只追加新记录。
        trace_file = self.path.with_suffix(".jsonl")
        session.tracer.export(trace_file)
        session.tracer.export(trace_file)
        lines = trace_file.read_text(encoding="utf8").splitlines()
        self.assertEqual(len(lines), len(session.tracer.spans))
        raw = "\n".join(lines)
        for secret in ("sk-secret-key-999", "机密营收问题", "SELECT", "missing_col", "paid_cents", "22000"):
            self.assertNotIn(secret, raw)
        # 确认未提供用量时 JSON 中写 null。
        parsed_main_gens = [json.loads(line) for line in lines if json.loads(line)["stage"] == "main.generate"]
        self.assertIsNone(parsed_main_gens[1]["input_tokens"])
        self.assertIsNone(parsed_main_gens[1]["output_tokens"])

        session.tracer.release(trace_file)
        self.assertEqual(session.tracer.spans, [])
        self.assertEqual(len(trace_file.read_text(encoding="utf8").splitlines()), len(lines))

        # 释放后再来一轮，增量导出只追加新一轮的 Span。
        chats.ask(turn1["session"], "查询用户表", True)
        session.tracer.export(trace_file)
        session.tracer.export(trace_file)
        self.assertEqual(len(trace_file.read_text(encoding="utf8").splitlines()), len(lines) + 1)

    def test_main_agent_shared_deadline_stops_second_subquery(self):
        clock = FakeClock(1000.0)
        main_responses = [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            self._tool_call("c1", "统计订单数"),
                            self._tool_call("c2", "统计退款额"),
                        ],
                    },
                }],
            },
        ]

        def slow_first_sql(_req):
            # 第一个子查询完成时已耗尽外层 5 秒总预算。
            clock.advance(5.5)
            return {"choices": [{"finish_reason": "stop", "message": {"content": "SELECT COUNT(*) FROM orders"}}]}

        chats = self._make_dual(main_responses, [slow_first_sql], clock=clock, request_timeout=5.0)
        res = chats.ask("", "查两项", True)
        self.assertEqual(res["main_calls"], 1)
        self.assertEqual(len(res["tools"]), 1)
        self.assertEqual(res["tools"][0]["reason"], "TIMEOUT")
        self.assertEqual(res["tools"][0]["executions"], 0)
        session, _ = chats.sessions[res["session"]]
        root = session.tracer.spans[-1]
        self.assertEqual(root["status"], "failed")
        self.assertEqual(root["error_code"], "TIMEOUT")
        self.assertEqual(root["stop_reason"], "TIMEOUT")

    def test_planner_trace_tree_and_outer_release(self):
        trace_file = self.path.with_suffix(".jsonl")
        plan_call = dict(
            type="function",
            id="p1",
            function=dict(
                name="plan_monthly",
                arguments=json.dumps(dict(start="2025-03", end="2025-04", steps=["net"])),
            ),
        )
        main_responses = [
            {
                "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [plan_call]}}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 25},
            },
            {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "RANGE"}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 5},
            },
        ]
        local_responses = [
            {"choices": [{"finish_reason": "stop", "message": {"content": "SELECT 0"}}]},
            {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {"content": "SELECT '2025-03',13500 UNION ALL SELECT '2025-04',7000"},
                }],
            },
        ]
        chats = self._make_dual(main_responses, local_responses, trace_path=trace_file)
        res = chats.ask("", "月度分析", True)
        self.assertIn("最高月 2025-03", res["reply"])
        # 外层 Conversations.ask 结束时统一导出并释放内存中的 Span。
        session, _ = chats.sessions[res["session"]]
        self.assertEqual(session.tracer.spans, [])

        exported = [json.loads(line) for line in trace_file.read_text(encoding="utf8").splitlines()]
        roots = [s for s in exported if s["parent_span_id"] is None]
        self.assertEqual(len(roots), 1)
        root = roots[0]
        self.assertEqual(root["stage"], "request")
        self.assertEqual(root["replans"], 1)
        self.assertEqual(root["main_calls"], 2)
        self.assertEqual(root["tool_calls"], 2)
        self.assertEqual(len({s["trace_id"] for s in exported}), 1)
        by_id = {s["span_id"]: s for s in exported}
        planner_runs = [s for s in exported if s["stage"] == "planner.run"]
        planner_replans = [s for s in exported if s["stage"] == "planner.replan"]
        self.assertEqual(len(planner_runs), 1)
        self.assertEqual(planner_runs[0]["parent_span_id"], root["span_id"])
        self.assertEqual(len(planner_replans), 1)
        self.assertEqual(planner_replans[0]["parent_span_id"], planner_runs[0]["span_id"])
        self.assertEqual((planner_replans[0]["input_tokens"], planner_replans[0]["output_tokens"]), (40, 5))
        for s in exported:
            if s["parent_span_id"] is not None:
                self.assertIn(s["parent_span_id"], by_id)


if __name__ == "__main__":
    unittest.main()
