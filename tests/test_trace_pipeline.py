"""离线验证请求树与实际调用一一对应。"""
import json
from unittest.mock import patch

import httpx

from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.verification.policy import Policy
from datapilot_agent.web import Conversations
from tests.test_team import SessionCase, ScriptedClient
from tests.test_verification import BAD, GOOD, QUESTION


class PipelineTraceTest(SessionCase):
    def records(self, session, stage):
        return [s for s in session.tracer.spans if s["stage"] == stage]

    def test_queue_timeout(self):
        client = ScriptedClient()
        client.provider = "local"
        path = self.path.with_suffix(".jsonl")
        chats = Conversations(client, self.path, request_timeout=.001, trace_path=path)
        with chats.lock:
            self.assertEqual(chats.ask("", QUESTION)["reason"], "TIMEOUT")
        wait, root = map(json.loads, path.read_text(encoding="utf8").splitlines())
        self.assertEqual(wait["stage"], "queue.wait")
        self.assertEqual(wait["parent_span_id"], root["span_id"])
        self.assertEqual(root["stop_reason"], "TIMEOUT")
        self.assertFalse(chats.sessions or client.requests)

    def test_counterexample(self):
        session = ChatSession(ScriptedClient(BAD, GOOD), self.db, policy=Policy("I"))
        session.ask(QUESTION)
        snapshots = self.records(session, "probe.execute")
        self.assertEqual([s["snapshot_index"] for s in snapshots], [1, 2])
        first, second = self.records(session, "verify.decision")
        self.assertTrue(first["counterexample"])
        self.assertFalse(second["completed"])
        self.assertEqual(self.records(session, "policy.decide")[1]["reason"], "REVISED_UNVERIFIED")
        self.assertTrue(session.tracer.spans[-1]["revised_unverified"])
        a, b = self.records(session, "attempt")
        self.assertEqual(b["previous_candidate_id"], a["candidate_id"])
        self.assertEqual(b["revision_reason"], "DUPLICATED_ORDER_AMOUNT")

    def test_warning(self):
        session = ChatSession(ScriptedClient(BAD), self.db, policy=Policy("I"))
        with patch("datapilot_agent.verification.probe.Snapshot.execute", side_effect=ValueError):
            session.ask(QUESTION)
        self.assertEqual(len(self.records(session, "probe.execute")), 1)
        self.assertTrue(session.tracer.spans[-1]["warning"])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "SUCCESS")
        self.assertEqual(self.records(session, "verify.decision")[0]["error_code"], "PROBE_ERROR")

    def test_disabled(self):
        session = self.session(BAD)
        session.ask(QUESTION)
        self.assertEqual(self.records(session, "policy.decide")[0]["reason"], "DISABLED")
        self.assertFalse(self.records(session, "probe.execute"))

    def test_skip_reasons(self):
        for sql, question, reason in [
            ("SELECT 1 WHERE 0", QUESTION, "EMPTY_RESULT"),
            ("SELECT NULL", QUESTION, "UNSUPPORTED_SHAPE"),
            (BAD, "订单数", "UNSUPPORTED_METRIC"),
            (GOOD, QUESTION, "BELOW_THRESHOLD"),
        ]:
            session = ChatSession(ScriptedClient(sql), self.db, policy=Policy("I"))
            session.ask(question)
            event, = self.records(session, "policy.decide")
            self.assertEqual(event["reason"], reason)
            self.assertFalse(event["triggered"])

    def test_client_errors(self):
        for status, code in [(503, "MODEL_UNAVAILABLE"), (200, "INVALID_RESPONSE"), (0, "NETWORK_ERROR")]:
            def handler(request):
                if not status:
                    raise httpx.ConnectError("private-server")
                return httpx.Response(status, json={"private": "private-server"})

            client = ChatClient("local", "sql-test", "http://127.0.0.1:8000/v1", "",
                                transport=httpx.MockTransport(handler))
            session = ChatSession(client, self.db)
            with self.assertRaises(RuntimeError):
                session.ask(QUESTION)
            self.assertEqual(self.records(session, "llm.generate")[0]["error_code"], code)
            self.assertEqual(session.tracer.spans[-1]["stop_reason"], code)
            self.assertNotIn("private-server", str(session.tracer.spans))

    def test_monthly_source(self):
        for sql, source in [("SELECT 0", "fallback"),
                            ("SELECT '2025-04',7000 UNION ALL SELECT '2025-03',13500", "model")]:
            session = self.session(sql)
            session.ask("按月统计2025年3月和4月的净销售额")
            event, = self.records(session, "monthly.verify")
            self.assertEqual(event["monthly_source"], source)
            self.assertEqual(session.tracer.spans[-1]["monthly_source"], source)
            self.assertNotIn("13500", str(session.tracer.spans))
