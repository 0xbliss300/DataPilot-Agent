"""D4 离线回归。模型只接收普通契约反馈。"""
from unittest.mock import patch

from tests.test_team import SessionCase, ScriptedClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.verification.policy import Policy, revision_stats
from datapilot_agent.verification.risk import score

QUESTION = "2025 年 3 月的净销售额，单位分"
BAD = """SELECT SUM(o.paid_cents - COALESCE(r.cents,0))
FROM orders o LEFT JOIN refunds r ON o.id=r.order_id
WHERE o.day >= '2025-03-01' AND o.day < '2025-04-01'"""
GOOD = """WITH r AS (SELECT order_id, SUM(cents) AS cents FROM refunds GROUP BY order_id)
""" + BAD.replace("JOIN refunds r", "JOIN r")


class VerificationTest(SessionCase):
    def chat(self, *queries, policy=None, budget=3):
        return ChatSession(ScriptedClient(*queries), self.db, max_attempts=budget,
                           policy=policy or Policy("I"))

    def test_risk(self):
        self.assertEqual(score(GOOD).value, 0)
        self.assertEqual(score(BAD).value, .6)
        sql = BAD.replace("SUM(", "SUM(DISTINCT ").replace(" < ", " <= ") + " AND r.cents > 0"
        self.assertEqual(score(sql).value, 1)
        self.assertEqual(len(score(sql).tags), 4)
        self.assertEqual(score(BAD.replace("SUM(o.paid_cents - COALESCE(r.cents,0))", "COUNT(*)")).value, .6)

    def test_repair(self):
        s = self.chat(BAD, GOOD)
        self.assertIn("13500", s.ask(QUESTION))
        self.assertEqual(s.client.requests[1].feedback["code"], "DUPLICATED_ORDER_AMOUNT")
        self.assertEqual(s.last_state.probe_calls, 2)
        self.assertEqual(self.db.executions, 2)
        self.assertEqual(s.tracer.spans[-1]["probe_calls"], 2)

    def test_invariants(self):
        for sql, verdict in [(GOOD, "pass"), (GOOD.replace("LEFT JOIN", "JOIN"), "revise"),
                             (GOOD.replace(" < ", " <= "), "revise")]:
            s = self.chat(sql, GOOD, policy=Policy("I", threshold=0))
            s.ask(QUESTION)
            self.assertEqual(s.last_state.decision.verdict, verdict)

    def test_combined_errors(self):
        s = self.chat(BAD.replace("LEFT JOIN", "JOIN"), GOOD)
        self.assertIn("13500", s.ask(QUESTION))
        self.assertEqual(s.last_state.decision.verdict, "revise")

    def test_authorization_and_timeout(self):
        from datapilot_agent.verification.probe import Snapshot
        from datapilot_agent.resource.base import QueryDenied
        for sql in ("SELECT * FROM sqlite_master", "DELETE FROM orders", "SELECT 1; SELECT 2"):
            with self.assertRaises(QueryDenied):
                Snapshot([], []).execute(sql)
        s = self.chat(BAD)
        with patch.object(s.client, "generate", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                s.ask(QUESTION)
        self.assertEqual((s.last_state.llm_calls, s.last_state.probe_calls), (1, 0))

    def test_empty_quota_and_ties(self):
        self.assertFalse(Policy.batch("I", {"a": .9}).selected)
        self.assertEqual(Policy.batch("I", dict.fromkeys("dcba", .1)).selected, {"a"})
        s = self.chat("SELECT missing", BAD, GOOD)
        self.assertIn("13500", s.ask(QUESTION))
        self.assertEqual(s.last_state.probe_calls, 2)

    def test_stop(self):
        s = self.chat(BAD, BAD)
        with self.assertRaises(RuntimeError):
            s.ask(QUESTION)
        self.assertEqual((s.last_state.probe_calls, s.last_state.sql_executions), (2, 1))
        s = self.chat(BAD, budget=1)
        with self.assertRaises(ValueError):
            s.ask(QUESTION)
        self.assertEqual(s.last_state.stop_reason, "BUDGET_EXHAUSTED")

    def test_skip(self):
        for q, sql in [("2025年3月退款笔数", BAD), ("2025年3月净销售额，单位元", BAD),
                       (QUESTION, "SELECT 1,2"), (QUESTION, "SELECT NULL"), (QUESTION, "SELECT 1 WHERE 0")]:
            s = self.chat(sql, policy=Policy("I", threshold=0))
            s.ask(q)
            self.assertEqual(s.last_state.decision.verdict, "not_applicable")
            self.assertEqual(s.last_state.probe_calls, 0)

    def test_failure(self):
        with patch("datapilot_agent.verification.probe.Snapshot.execute", side_effect=ValueError):
            s = self.chat(BAD)
            self.assertIn("未完成复查", s.ask(QUESTION))
            self.assertEqual(s.last_state.probe_calls, 1)
            self.assertEqual(len(s.client.requests), 1)

    def test_batch(self):
        scores = {str(i): i / 10 for i in range(10)}
        h, i = [Policy.batch(group, scores) for group in "HI"]
        self.assertEqual(i.selected, {"7", "8", "9"})
        self.assertEqual(h.selected, Policy.batch("H", scores).selected)
        self.assertEqual(len(h.selected), 3)
        for policy in (h, i):
            key = next(iter(policy.selected))
            for expected in (2, 0):
                s = self.chat(BAD, GOOD, policy=policy)
                s.ask(QUESTION, item_id=key)
                self.assertEqual(s.last_state.probe_calls, expected)
        s = self.chat(BAD, policy=Policy("F"))
        s.ask(QUESTION)
        self.assertEqual(s.last_state.probe_calls, 0)

    def test_equal_budget_replay(self):
        # 相同首轮，三题有重复累计风险。验证实际开销，不对真实模型收益作推断。
        frozen = {i: BAD if i >= 7 else GOOD for i in range(10)}
        scores = {i: score(sql).value for i, sql in frozen.items()}
        for group, calls in (("F", 0), ("H", 6), ("I", 6)):
            policy = Policy.batch(group, scores)
            probes = 0
            for key, sql in frozen.items():
                s = self.chat(sql, GOOD, policy=policy)
                s.ask(QUESTION, item_id=key)
                probes += s.last_state.probe_calls
                self.assertEqual(s.last_state.llm_calls, 1 + int(key in policy.selected and sql == BAD))
            self.assertEqual(probes, calls)
            self.assertEqual(policy.used, policy.selected)

    def test_regression(self):
        self.assertEqual(revision_stats([(True, False), (False, True), (True, True)]),
                         dict(revised=3, fixed=1, regressed=1))
