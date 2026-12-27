"""SQL 团队的失败记录与直接追问衔接。"""
from unittest.mock import patch

from datapilot_agent.action.base import ActionOutput
from datapilot_agent.action.clarify_action import ClarifyAction
from datapilot_agent.action.results import ClarifyResult
from datapilot_agent.core.middleware import LoopGuardMiddleware
from tests.test_team import SessionCase


class MiddlewareTeamTests(SessionCase):
    def test_retry_uses_one_memory_failure_write(self):
        session = self.session("SELECT missing", "SELECT 1")
        context = session.root_context()

        class FailureSet(set):
            def __init__(self):
                super().__init__()
                self.writes = []

            def add(self, key):
                self.writes.append(key)
                super().add(key)

        failures = FailureSet()
        record = LoopGuardMiddleware.record_failure

        def observe(guard, sql, code):
            self.assertIs(guard.seen_failures, failures)
            return record(guard, sql, code)

        with patch.object(session.memory.execution, "failures", return_value=failures), patch.object(
                LoopGuardMiddleware, "record_failure", observe):
            self.assertIn("| 1 |", session.ask("订单数", context=context))
        self.assertEqual(failures.writes, [("SELECT missing", "UNKNOWN_COLUMN")])

    def test_clarification_reuse_matches_exact_child_and_consumes_once(self):
        session = self.session("SELECT 1", "SELECT 2", "SELECT 3", "SELECT 4")
        root = session.root_context(agent_name="main")
        child = root.child("sql_analyst")
        question = "统计订单"
        output = ActionOutput.success(ClarifyResult(resolved_question="已解析的订单问题"))
        try:
            with session._reuse_clarification(child, question, output):
                session.ask(question, context=root.child("sql_analyst"))
                session.ask("另一个问题", context=child)
                session.ask(question, context=child)
                session.ask(question, context=child)
        finally:
            session.memory.release(root)
        self.assertEqual([request.question for request in session.client.requests],
                         [question, "另一个问题", "已解析的订单问题", question])

    def test_unconsumed_clarification_is_cleared_after_error(self):
        session = self.session("SELECT 1")
        root = session.root_context(agent_name="main")
        child = root.child("sql_analyst")
        question = "统计订单"
        output = ActionOutput.success(ClarifyResult(resolved_question="已解析的订单问题"))
        run = ClarifyAction.run
        try:
            with self.assertRaises(RuntimeError), session._reuse_clarification(child, question, output):
                raise RuntimeError("跳过本轮查询")
            with patch.object(ClarifyAction, "run", autospec=True, side_effect=run) as resolve:
                session.ask(question, context=child)
            resolve.assert_called_once()
        finally:
            session.memory.release(root)
