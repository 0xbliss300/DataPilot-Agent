"""执行阶段必须遵守冻结的配置与剩余时间。"""
from dataclasses import replace
from unittest.mock import patch

import httpx

from datapilot_agent.action.base import ActionOutput
from datapilot_agent.action.results import RenderResult
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.llm.main_client import MainClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.verification.policy import Policy
from datapilot_agent.verification.probe import Snapshot
from tests.test_core_framework import FakeClock, SpyResource
from tests.test_team import ScriptedClient, SessionCase
from tests.test_verification import QUESTION, BAD


class RuntimeTest(SessionCase):
    def http_session(self, handler):
        client = ChatClient("local", "sql-test", "http://localhost/v1", "", httpx.MockTransport(handler))
        return ChatSession(client, self.db)

    def test_identity_conflict_missing_and_match(self):
        for identity in ("other", None, "sql-test"):
            data = {"choices": [{"finish_reason": "stop", "message": {"content": "SELECT 1"}}]}
            if identity:
                data["model"] = identity
            session = self.http_session(lambda req: httpx.Response(200, json=data))
            if identity == "other":
                with self.assertRaisesRegex(RuntimeError, "MODEL_MISMATCH"):
                    session.ask("订单数")
                self.assertEqual(session.last_state.sql_executions, 0)
            else:
                session.ask("订单数")
            gen = next(s for s in session.tracer.spans if s["stage"] == "llm.generate")
            self.assertIs(gen["model_verified"], identity == "sql-test")
            self.assertEqual(gen["root_request_id"], gen["request_id"])
            self.assertIsNone(gen["parent_request_id"])

    def test_main_identity_checked_before_tool_parsing(self):
        env = dict(OPENAI_MODEL="main", OPENAI_BASE_URL="https://test.invalid", OPENAI_API_KEY="dummy")
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"model": "unexpected"}))
        with patch.dict("os.environ", env, clear=True):
            client = MainClient(self.path.parent / ".env", transport)
        with self.assertRaisesRegex(RuntimeError, "MODEL_MISMATCH"):
            client.complete([])
        self.assertFalse(client.model_verified)

    def test_policy_and_prompt_drift_stop_before_llm(self):
        for drift in ("policy", "prompt"):
            session = self.session("SELECT 1")
            context = session.root_context()
            if drift == "policy":
                session.policy = Policy("H")
            else:
                session.client.prompt_version = "other"
            with self.assertRaises(ValueError):
                session.ask("订单数", context=context)
            self.assertFalse(session.client.requests)

    def test_child_row_limit_does_not_reuse_wider_result(self):
        sql = "SELECT id FROM orders"
        session = self.session(sql, sql)
        root = session.root_context()
        cache = {}
        session.ask("订单", turn_cache=cache, context=root)
        child = root.child("sql_analyst", execution=replace(root.execution, max_rows=1))
        with self.assertRaisesRegex(ValueError, "超过 1 行"):
            session.ask("订单", turn_cache=cache, context=child)
        self.assertEqual(session.last_state.cache_hits, 0)
        self.assertEqual(session.tracer.spans[-1]["max_rows"], 1)

    def test_llm_cap_even_without_overall_deadline(self):
        clock = FakeClock()

        class Legacy(ScriptedClient):
            def generate(self, request):
                clock.advance(1)
                return super().generate(request)

        session = ChatSession(Legacy("SELECT 1"), self.db, llm_timeout=1, clock=clock)
        with self.assertRaises(TimeoutError):
            session.ask("订单数")
        self.assertEqual(session.last_state.sql_executions, 0)

    def test_network_timeout(self):
        def slow(req):
            raise httpx.ReadTimeout("secret")
        session = self.http_session(slow)
        with self.assertRaises(TimeoutError):
            session.ask("订单数")
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")
        self.assertNotIn("secret", str(session.tracer.spans))

    def test_sqlite_timeout_classification(self):
        session = self.session("SELECT COUNT(*) FROM orders")
        with patch("datapilot_agent.resource.sqlite_db.monotonic", side_effect=[0, 3]):
            with self.assertRaises(TimeoutError):
                session.ask("订单数")
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")

    def test_after_sql_and_render(self):
        for stage in ("sql", "render"):
            clock = FakeClock()
            resource = SpyResource(self.db, on_execute=lambda *_: clock.advance(stage == "sql"))
            session = ChatSession(ScriptedClient("SELECT 1"), resource, request_timeout=1, clock=clock)
            def render(context, payload):
                clock.advance(1)
                return ActionOutput.success(RenderResult("late"))
            with patch.object(RenderAction, "run", side_effect=render) as renderer:
                with self.assertRaises(TimeoutError):
                    session.ask("订单数")
            self.assertEqual(renderer.call_count, int(stage == "render"))
            self.assertEqual(session.last_state.stop_reason, "TIMEOUT")

    def test_probe_timeout_stops_followup(self):
        for late_call in (1, 2):
            clock = FakeClock()
            original = Snapshot.execute
            calls = []
            def slow(db, sql, **kwargs):
                calls.append(sql)
                if len(calls) == late_call:
                    clock.advance(1)
                return original(db, sql, **kwargs)
            session = ChatSession(ScriptedClient(BAD), self.db, policy=Policy("I"),
                                  request_timeout=1, clock=clock)
            with patch.object(Snapshot, "execute", slow), self.assertRaises(TimeoutError):
                session.ask(QUESTION)
            self.assertEqual(session.last_state.probe_calls, late_call)
            self.assertEqual(session.last_state.llm_calls, 1)
            self.assertIsNone(session.last_state.feedback)
