"""离线验证请求快照、时间上限、在线配置与批次复查资格。"""
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import unittest
from unittest.mock import patch

from datapilot_agent.core.budget import TimeBudget
from datapilot_agent.core.config import ExecutionConfig, ModelConfig, VerificationConfig, load_config
from datapilot_agent.core.context import AgentContext
from datapilot_agent.verification.policy import Policy


class ContextTest(unittest.TestCase):
    def test_deadline_is_minimum_and_never_renewed(self):
        for timeout, deadline in ((10, 14), (4, 20)):
            budget = TimeBudget.create(timeout, now=10, deadline=deadline)
            self.assertEqual(budget.stage_timeout(5, now=13), 1)
            with self.assertRaises(TimeoutError):
                budget.check(now=14)
        unlimited = TimeBudget.create(now=0)
        self.assertIsNone(unlimited.remaining_seconds(now=99))
        self.assertEqual(unlimited.stage_timeout(2), 2)
        for value in (0, -1, True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                TimeBudget.create(value)
            with self.assertRaises(ValueError):
                unlimited.stage_timeout(value)

    def test_lineage_and_frozen_configs(self):
        root = AgentContext("conv", "root", "main", agent_name="main", deadline=100)
        plan = root.child("planner", model=replace(root.model, prompt_version="planner-v1"))
        sql = plan.child("sql_analyst", model=ModelConfig("local", "sql", "sql-local-v1"))
        self.assertEqual(sql.root_request_id, root.request_id)
        self.assertEqual(sql.parent_request_id, plan.request_id)
        self.assertIs(sql.budget, root.budget)
        self.assertIs(sql.verification, root.verification)
        self.assertEqual(sql.trace_fields()["model_version"], "sql")
        self.assertEqual(sql.trace_fields()["source"], "local")
        self.assertEqual(root.prompt_version, "sql-v1")
        for obj, field in ((sql, "model"), (sql.model, "provider"), (sql.execution, "max_rows"),
                           (sql.verification, "strategy"), (sql.budget, "started_at")):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, field, None)

    def test_child_cannot_expand_limits(self):
        root = AgentContext("conv", "root", "m", deadline=10)
        child = root.child("sql_analyst", deadline=9, execution=replace(root.execution, max_rows=10))
        self.assertEqual(child.deadline, 9)
        self.assertEqual(child.max_rows, 10)
        for args in (dict(deadline=11), dict(execution=root.execution), dict(execution=ExecutionConfig()),
                     dict(model=replace(root.model, model_version="changed")), dict(request_id="root")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                child.child("sql_analyst", **args)
        with self.assertRaises(ValueError):
            ExecutionConfig(read_only=False)

    def test_batch_quota_and_policy_config(self):
        policy = Policy.batch("I", {"a": .9, "b": .1}, ratio=.5)
        self.assertEqual(policy.config, VerificationConfig("I", .5, .5, 42))
        for rid, expected in (("r1", True), ("r2", False)):
            ctx = AgentContext("conv", rid, "m", verification=policy.config)
            self.assertIs(ctx.verification, policy.config)
            self.assertIs(policy.claim("a", .9), expected)
        self.assertEqual(policy.used, {"a"})
        with self.assertRaises(AttributeError):
            policy.threshold = .9

    def test_online_defaults_and_precedence(self):
        defaults = load_config(env={})
        self.assertEqual(defaults.request_timeout, 120)
        self.assertEqual(defaults.model.timeout_seconds, 60)
        self.assertEqual(defaults.execution, ExecutionConfig())
        self.assertEqual(defaults.verification, VerificationConfig())
        env = {"LLM_PROVIDER": "local", "DATAPILOT_MAX_ROWS": "60", "DATAPILOT_SEED": "0"}
        with patch.object(Path, "read_text", return_value="execution: {max_rows: 80, timeout_seconds: 1}"):
            config = load_config("test.yaml", env=env, max_rows=30)
            self.assertEqual(config.execution.max_rows, 30)
            self.assertEqual(config.execution.sql_timeout, 1)
            self.assertEqual(config.verification.seed, 0)
            self.assertEqual(config.model.model_version, "sft-v3-e2")
            self.assertEqual(load_config("test.yaml", env=env).execution.max_rows, 60)

    def test_invalid_online_config_fails_closed(self):
        for provider in ("openai", "anthropic"):
            with self.assertRaisesRegex(ValueError, provider.upper() + "_MODEL"):
                load_config(env={"LLM_PROVIDER": provider})
        for raw in ("!!python/object:unknown {}", "execution: {max_row: 9}", "execution: {read_only: false}",
                    "verification: {risk_threshold: .nan}", "request_timeout: 0", "execution: {max_rows: true}",
                    "execution: {max_rows: 5, max_rows: 100}", "execution: {max_rows: 101}",
                    "execution: {timeout_seconds: 2.01}"):
            with self.subTest(raw=raw), patch.object(Path, "read_text", return_value=raw):
                with self.assertRaises(ValueError):
                    load_config("test.yaml", env={})
