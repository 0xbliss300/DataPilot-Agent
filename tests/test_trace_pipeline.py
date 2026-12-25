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

    def test_strategy_h_and_batch_reasons(self):
        # 策略 H：seed=0, ratio=1.0 -> SAMPLED; ratio=0.0 -> NOT_SAMPLED
        sampled_session = ChatSession(
            ScriptedClient(BAD, GOOD), self.db,
            policy=Policy("H", ratio=1.0, seed=0),
        )
        sampled_session.ask(QUESTION)
        p_event = self.records(sampled_session, "policy.decide")[0]
        self.assertEqual(p_event["reason"], "SAMPLED")
        self.assertTrue(p_event["selected"])
        self.assertEqual(p_event["probe_budget_ratio"], 1.0)
        self.assertEqual(p_event["seed"], 0)
        snapshots = self.records(sampled_session, "probe.execute")
        self.assertEqual([s["snapshot"] for s in snapshots], ["A", "B"])
        self.assertTrue(all(s.get("stage_timeout_ms") is not None for s in snapshots))

        not_sampled = ChatSession(
            ScriptedClient(BAD), self.db,
            policy=Policy("H", ratio=0.0, seed=0),
        )
        not_sampled.ask(QUESTION)
        ns_event = self.records(not_sampled, "policy.decide")[0]
        self.assertEqual(ns_event["reason"], "NOT_SAMPLED")
        self.assertFalse(ns_event["selected"])

        # 批次：NOT_SELECTED 和 QUOTA_USED
        batch_policy = Policy.batch("I", {"item-1": 1.0, "item-2": 0.1}, ratio=0.5, seed=42)
        not_selected = ChatSession(ScriptedClient(BAD), self.db, policy=batch_policy)
        not_selected.ask(QUESTION, item_id="item-2")
        self.assertEqual(self.records(not_selected, "policy.decide")[0]["reason"], "NOT_SELECTED")

        first = ChatSession(ScriptedClient(BAD, GOOD), self.db, policy=batch_policy)
        first.ask(QUESTION, item_id="item-1")
        self.assertEqual(self.records(first, "policy.decide")[0]["reason"], "SELECTED")
        self.assertEqual(self.records(first, "policy.decide")[0]["risk_threshold"], batch_policy.threshold)

        second = ChatSession(ScriptedClient(BAD), self.db, policy=batch_policy)
        second.ask(QUESTION, item_id="item-1")
        self.assertEqual(self.records(second, "policy.decide")[0]["reason"], "QUOTA_USED")

    def test_already_verified_and_sql_retry_summary(self):
        # 重复生成同一反例 SQL -> 第二次尝试走 ALREADY_VERIFIED
        session = ChatSession(ScriptedClient(BAD, BAD), self.db, policy=Policy("I"))
        with self.assertRaises(RuntimeError):
            session.ask(QUESTION)
        decisions = self.records(session, "policy.decide")
        self.assertEqual(decisions[1]["reason"], "ALREADY_VERIFIED")
        first_ver = self.records(session, "verify.decision")[0]
        self.assertEqual(first_ver["error_code"], "DUPLICATED_ORDER_AMOUNT")
        self.assertIn("risk", first_ver)
        self.assertIn("tags", first_ver)

        # SQL 报错触发修订 -> TraceSummary.revision_triggered == True 且 counterexample_count == 0
        sql_retry = ChatSession(ScriptedClient("SELECT nonexistent_col FROM orders", GOOD), self.db)
        sql_retry.ask(QUESTION)
        summary = sql_retry.tracer.summaries[-1]
        self.assertEqual(summary["retry_count"], 1)
        self.assertTrue(summary["revision_triggered"])
        self.assertEqual(summary["counterexample_count"], 0)
        self.assertIsNotNone(self.records(sql_retry, "llm.generate")[0]["stage_timeout_ms"])
        self.assertIsNotNone(self.records(sql_retry, "sql.execute")[0]["stage_timeout_ms"])

    def test_planner_replan_trace(self):
        from datapilot_agent.llm.main_client import MainClient

        def make_plan(steps):
            return [dict(type="function", id="p", function=dict(
                name="plan_monthly",
                arguments=json.dumps(dict(start="2025-03", end="2025-04", steps=steps)),
            ))]

        answers = [make_plan(["net"]), "RANGE"]
        trace_file = self.path.with_suffix(".jsonl")

        def handler(req):
            answer = answers.pop(0)
            msg = dict(role="assistant", content=None)
            if isinstance(answer, list):
                msg["tool_calls"] = answer
            else:
                msg["content"] = answer
            choice = dict(message=msg, finish_reason="tool_calls" if isinstance(answer, list) else "stop")
            return httpx.Response(200, json=dict(choices=[choice]))

        env = dict(OPENAI_MODEL="test", OPENAI_BASE_URL="https://test.invalid/v1", OPENAI_API_KEY="dummy")
        with patch.dict("os.environ", env, clear=True):
            main = MainClient(self.path.parent / ".env", httpx.MockTransport(handler))
        local = ScriptedClient("SELECT 0", "SELECT '2025-03',13500 UNION ALL SELECT '2025-04',7000")
        local.provider = "local"
        chats = Conversations(local, self.path, lambda: main, trace_path=trace_file)
        result = chats.ask("", "分析", True)
        self.assertIn("最高月 2025-03", result["reply"])
        spans = [json.loads(line) for line in trace_file.read_text(encoding="utf8").splitlines()]
        stages = {s["stage"] for s in spans}
        for stage in ("main.generate", "planner.run", "planner.validate", "planner.check", "planner.replan"):
            self.assertIn(stage, stages)
        replan = next(s for s in spans if s["stage"] == "planner.replan")
        self.assertEqual(replan["replan_strategy"], "RANGE")
        self.assertIsNotNone(replan["stage_timeout_ms"])
        main_gen = next(s for s in spans if s["stage"] == "main.generate")
        self.assertIsNotNone(main_gen["stage_timeout_ms"])
