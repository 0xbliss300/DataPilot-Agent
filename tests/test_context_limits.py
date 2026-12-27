"""子请求和会话入口采用相同的执行限制，外部预算不可延长总时限。"""
from dataclasses import replace

from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.core.config import ModelConfig, VerificationConfig
from datapilot_agent.qa import ChatSession
from tests.test_core_framework import FakeClock
from tests.test_team import ScriptedClient, SessionCase


class ContextLimitsTest(SessionCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.session = ChatSession(
            ScriptedClient("SELECT 1"), self.db, request_timeout=5, clock=self.clock,
        )

    def test_same_role_can_reduce_model_timeout(self):
        root = self.session.root_context()
        model = replace(root.model, timeout_seconds=1)
        child = root.child(root.agent_name, model=model)
        self.assertEqual(child.llm_timeout, 1)
        self.session.ask("订单数", context=child)

    def test_root_snapshot_rejects_sql_model_drift(self):
        for model in (replace(self.session.model, prompt_version="other"),
                      replace(self.session.model, timeout_seconds=self.session.llm_timeout + 1)):
            with self.subTest(model=model), self.assertRaises(ValueError):
                self.session.root_context(model=model)

    def test_root_model_override_can_change_identity_for_another_role(self):
        main = ModelConfig("openai", "assistant", "main-v1", 3)
        context = self.session.root_context(agent_name="main", model=main)
        self.assertIs(context.model, main)
        with self.assertRaises(ValueError):
            self.session.root_context(agent_name="main", model=replace(main, timeout_seconds=61))

    def test_submit_rejects_external_context_with_weaker_limits(self):
        root = self.session.root_context()
        changes = (
            dict(execution=replace(root.execution, max_attempts=3)),
            dict(execution=replace(root.execution, max_rows=101)),
            dict(execution=replace(root.execution, sql_timeout=3)),
            dict(model=replace(root.model, model_version="another")),
            dict(model=replace(root.model, timeout_seconds=61)),
            dict(verification=VerificationConfig("I")),
            dict(budget=TimeBudget.create(6, now=self.clock())),
            dict(budget=TimeBudget.create(now=self.clock())),
        )
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.session.ask("订单数", context=replace(root, **change))
        self.assertEqual(self.session.client.requests, [])

    def test_future_budget_cannot_defer_start(self):
        start = self.clock() + 100
        future = TimeBudget.create(5, now=start)
        with self.assertRaises(ValueError):
            self.session.root_context(budget=future)
        context = replace(self.session.root_context(), budget=future)
        with self.assertRaises(ValueError):
            self.session.ask("订单数", context=context)
        self.assertEqual(self.session.client.requests, [])

    def test_expired_budget_stays_expired_and_queue_counts(self):
        start = self.clock() - 3
        budget = TimeBudget(start, start + 5, self.clock())
        context = self.session.root_context(budget=budget)
        self.assertIs(context.budget, budget)
        self.assertEqual(context.remaining_seconds(self.clock()), 2)
        self.clock.advance(2)
        with self.assertRaises(TimeoutError):
            self.session.ask("订单数", context=context)
        self.assertEqual(self.session.client.requests, [])

    def test_invalid_per_request_timeout_does_not_disappear_behind_cap(self):
        for timeout in (True, float("nan"), float("inf"), -1, "1"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self.session.root_context(request_timeout=timeout)

    def test_legacy_limits_read_from_effective_config(self):
        self.assertEqual(self.session.max_attempts, self.session.execution.max_attempts)
        self.assertEqual(self.session.llm_timeout, self.session.model.timeout_seconds)
        self.assertEqual(self.session.prompt_version, self.session.model.prompt_version)
        with self.assertRaises(AttributeError):
            self.session.llm_timeout = 120
