"""从会话入口检查真实动作次序、缓存计数与失败边界。"""
from unittest.mock import patch

from datapilot_agent.action.executor import ActionExecutor
from datapilot_agent.action.monthly_action import reference_sql
from datapilot_agent.qa import ChatSession
from datapilot_agent.verification.policy import Policy
from tests.test_team import MAR_COUNT, APR_COUNT, ScriptedClient, SessionCase
from tests.test_verification import BAD, GOOD, QUESTION


MONTHLY = "2025年4月比3月净销售额变化多少，按金额"


class ActionIntegrationTest(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []
        execute = ActionExecutor.execute

        def record(executor, context, action, payload, **meta):
            self.calls.append((action.name, getattr(payload, "purpose", None)))
            return execute(executor, context, action, payload, **meta)

        spy = patch.object(ActionExecutor, "execute", record)
        spy.start()
        self.addCleanup(spy.stop)

    def test_followup_needs_this_sessions_confirmed_topic(self):
        session = self.session(MAR_COUNT, APR_COUNT)
        self.assertIn("补充年份", session.ask("那4月呢"))
        self.assertEqual(self.calls, [("clarify", None)])
        self.assertEqual(session.last_state.stop_reason, "MISSING_TOPIC")
        session.ask("2025年3月订单数")
        session.ask("那4月呢")
        self.assertEqual(session.client.requests[-1].question, "2025年4月订单数")
        self.assertEqual(session.last_state.stop_reason, "SUCCESS")

    def test_reference_reuses_identical_candidate(self):
        session = self.session(reference_sql("2025-04", "2025-03", "金额"))
        self.assertIn("-6500 分", session.ask(MONTHLY))
        self.assertEqual(self.calls, [
            ("clarify", None), ("sql", "candidate"), ("sql", "reference"),
            ("monthly", None), ("render", None),
        ])
        self.assertEqual(self.db.executions, 1)
        self.assertEqual(session.last_state.cache_hits, 1)
        self.assertEqual(session.last_state.monthly_source, "model")
        purposes = [e["sql_purpose"] for e in session.tracer.spans if e["stage"] in ("sql.execute", "sql.cache")]
        self.assertEqual(purposes, ["candidate", "reference"])
        for stage in ("sql.execute", "sql.cache", "monthly.verify", "render"):
            event, = [e for e in session.tracer.spans if e["stage"] == stage]
            self.assertEqual(event["status"], "success")

    def test_reference_denial_stops_before_comparison(self):
        session = self.session("SELECT 1")
        observed = []
        with patch("datapilot_agent.core.team.reference_sql", return_value="DELETE FROM orders"):
            with self.assertRaises(ValueError):
                session.ask(MONTHLY, observer=lambda sql, out, hit: observed.append((out.status, hit)))
        self.assertEqual(self.calls, [("clarify", None), ("sql", "candidate"), ("sql", "reference")])
        self.assertEqual(observed, [("success", False), ("denied", False)])
        self.assertEqual(session.last_state.stop_reason, "DENIED")
        self.assertEqual(self.db.executions, 1)
        self.assertFalse(session.memory.results)

    def test_timeout_does_not_run_reference(self):
        session = self.session("SELECT 1")
        with patch.object(self.db, "execute", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            session.ask(MONTHLY)
        self.assertEqual(self.calls, [("clarify", None), ("sql", "candidate")])
        self.assertEqual(session.last_state.stop_reason, "TIMEOUT")

    def test_repair_does_not_repeat_verification(self):
        session = ChatSession(ScriptedClient(BAD, GOOD), self.db, policy=Policy("I"))
        session.ask(QUESTION)
        self.assertEqual([name for name, _ in self.calls], ["clarify", "sql", "verify", "sql", "render"])
        events = [e for e in session.tracer.spans if e["stage"] == "verify.decision"]
        self.assertEqual([(e["status"], e["verdict"]) for e in events],
                         [("success", "revise"), ("success", "skipped")])

    def test_probe_failure_renders_warning_once(self):
        session = ChatSession(ScriptedClient(BAD), self.db, policy=Policy("I"))
        with patch("datapilot_agent.verification.probe.Snapshot.execute", side_effect=ValueError):
            reply = session.ask(QUESTION)
        self.assertEqual(reply.count("探针运行失败，未完成复查。"), 1)
        self.assertEqual([name for name, _ in self.calls], ["clarify", "sql", "verify", "render"])
        self.assertEqual(session.last_state.stop_reason, "SUCCESS")
