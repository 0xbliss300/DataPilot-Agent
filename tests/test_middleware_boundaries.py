"""兼容内置 SQL 守卫，同时验证通用管道的请求级状态。"""
import gc
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import weakref

from datapilot_agent.core.errors import BudgetExhaustedError, ContractViolationError
from datapilot_agent.core.middleware import (
    ActionCall,
    AgentMiddleware,
    BudgetGuardMiddleware,
    ContractGuardMiddleware,
    LoopGuardMiddleware,
    MiddlewarePipeline,
    ModelContractGuard,
    PermissionGuardMiddleware,
)
from datapilot_agent.resource.errors import QueryDenied


class TestMiddlewareBoundaries(unittest.TestCase):
    def test_generic_module_can_load_without_sql_modules(self):
        script = """
import sys
from datapilot_agent.core.middleware import MiddlewarePipeline, ModelContractGuard
pipeline = MiddlewarePipeline([ModelContractGuard()])
for name in ("action.payloads", "resource.schema", "core.sql_precheck"):
    assert f"datapilot_agent.{name}" not in sys.modules, name
"""
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", script],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_legacy_defaults_keep_sql_validation_and_error_order(self):
        pipeline = MiddlewarePipeline.with_defaults()
        self.assertIsInstance(pipeline.get(ContractGuardMiddleware), ModelContractGuard)
        guard = pipeline.get(PermissionGuardMiddleware)
        with self.assertRaises(QueryDenied):
            guard.before_action(None, "sql", "DELETE FROM orders")
        context = SimpleNamespace(request_id="req", model_version="demo", source="mock")
        request = SimpleNamespace(request_id="req", model_version="demo")
        response = SimpleNamespace(request_id="other", model_version="demo", source="mock",
                                   finish_reason="length")
        ModelContractGuard().before(context, request)
        for contract, code in ((ModelContractGuard(), "INVALID_RESPONSE"),
                               (pipeline.get(ContractGuardMiddleware), "TRUNCATED")):
            with self.assertRaises(ContractViolationError) as caught:
                contract.after(context, response)
            self.assertEqual(caught.exception.code, code)

    def test_legacy_guards_can_be_imported_after_sql_guard_module(self):
        script = """
from datapilot_agent.core.sql_guards import ContractGuardMiddleware as SQLGuard
from datapilot_agent.core.middleware import ContractGuardMiddleware
assert ContractGuardMiddleware is SQLGuard
"""
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", script],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_exception_text_does_not_select_business_codes(self):
        pipeline = MiddlewarePipeline.with_defaults()
        for exc, expected in (
            (RuntimeError("MODEL_MISMATCH"), "RUNTIME_ERROR"),
            (ValueError("TRUNCATED"), "INTERNAL_ERROR"),
            (ValueError("Budget exceeded"), "INTERNAL_ERROR"),
            (ContractViolationError("TRUNCATED"), "TRUNCATED"),
            (BudgetExhaustedError(), "BUDGET_EXHAUSTED"),
        ):
            with self.subTest(exc=exc):
                self.assertEqual(pipeline.classify_error(None, "llm.generate", exc).code, expected)

    def test_tool_capacity_checks_without_consuming(self):
        guard = BudgetGuardMiddleware(max_tool_calls=2)
        context = SimpleNamespace(budget=SimpleNamespace(check=lambda now: None))
        guard.ensure_tool_capacity(2)
        self.assertEqual(guard.tool_calls, 0)
        guard.before_action(context, "tool.invoke", None)
        with self.assertRaises(BudgetExhaustedError):
            guard.ensure_tool_capacity(2)
        self.assertEqual(guard.tool_calls, 1)
        guard.before_action(context, "tool.invoke", None)
        with self.assertRaises(BudgetExhaustedError):
            guard.before_action(context, "tool.invoke", None)
        self.assertEqual(guard.tool_calls, 2)

    def test_tool_budget_rejects_invalid_limits_and_can_deny_all_calls(self):
        for limit in (True, -1, 1.0, float("nan"), "1"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                BudgetGuardMiddleware(max_tool_calls=limit)
        guard = BudgetGuardMiddleware(max_tool_calls=0)
        guard.ensure_tool_capacity(0)
        with self.assertRaises(BudgetExhaustedError):
            guard.ensure_tool_capacity()

    def test_loop_reset_unbinds_external_failures(self):
        guard = LoopGuardMiddleware()
        previous = {("select 1", "SQL_ERROR")}
        guard.bind_failures(previous)
        guard.record_failure(" select 2 ", "SQL_ERROR")
        guard.before_action(None, "tool.query_sales", "orders")
        guard.reset()
        self.assertEqual(previous, {("select 1", "SQL_ERROR"), ("select 2", "SQL_ERROR")})
        self.assertFalse(guard.has_failure("select 1", "SQL_ERROR"))
        guard.before_action(None, "tool.query_sales", "orders")
        next_failures = set()
        guard.bind_failures(next_failures)
        guard.record_failure("select 3", "SQL_ERROR")
        self.assertEqual(next_failures, {("select 3", "SQL_ERROR")})

    def test_error_cache_keeps_identity_until_reset(self):
        class WeakError(RuntimeError):
            __hash__ = None

        class Recorder(AgentMiddleware):
            def __init__(self):
                self.stages = []

            def on_error(self, context, stage, exc):
                self.stages.append(stage)

        recorder = Recorder()
        pipeline = MiddlewarePipeline([recorder])
        error = WeakError("first")
        error_ref = weakref.ref(error)
        decision = pipeline.classify_error(None, "probe.execute", error)
        self.assertEqual(decision.code, "PROBE_ERROR")
        self.assertIs(pipeline.classify_error(None, "request", error), decision)
        del error
        gc.collect()
        self.assertIsNotNone(error_ref())
        self.assertEqual(pipeline.classify_error(None, "request", WeakError("second")).code,
                         "RUNTIME_ERROR")
        self.assertEqual(recorder.stages, ["probe.execute", "request"])
        pipeline.reset()
        gc.collect()
        self.assertIsNone(error_ref())

    def test_action_hook_adaptation_is_cached_and_recognizes_replacement(self):
        class Recorder(AgentMiddleware):
            def before_action(self, context, call):
                seen.append(call)

            def after_action(self, context, action, output):
                seen.append((action, output))

        seen = []
        recorder = Recorder()
        pipeline = MiddlewarePipeline([recorder])
        call = ActionCall("example", "payload")
        pipeline.run_action(None, call, lambda: "result")
        with patch("datapilot_agent.core.middleware.inspect.signature", side_effect=AssertionError):
            pipeline.run_action(None, call, lambda: "result")

        recorder.before_action = lambda context, action, payload: seen.append((action, payload))
        recorder.after_action = lambda context, action_call: seen.append(action_call)
        pipeline.run_action(None, call, lambda: "result")
        self.assertEqual(seen, [call, ("example", "result"), call, ("example", "result"),
                                ("example", "payload"), call])
