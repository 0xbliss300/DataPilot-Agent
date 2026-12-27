"""按同一口径核对请求内、实时链路、离线回放和多链统计。"""
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from datapilot_agent.core.errors import AgentError, classify_error
from datapilot_agent.resource.errors import ResourceDenied
from datapilot_agent.resource.stats import driver_call, operation
from datapilot_agent.tracer.reader import read_traces, statistics
from datapilot_agent.tracer.records import sanitize_span
from datapilot_agent.tracer.tracer import Tracer


class TraceSchemaConsistencyTest(unittest.TestCase):
    def test_resources_match_across_runtime_trace_and_offline_statistics(self):
        tracer = Tracer()
        expected = {}
        for index in range(2):
            state = SimpleNamespace(resource_stats={})
            with tracer.span(f"req-{index}", "request") as root:
                root["sql_precheck_denied"] = 1
                with tracer.span(f"req-{index}", "sql.execute") as event:
                    with operation(state, "business_db", event):
                        driver_call()
                with tracer.span(f"req-{index}", "sql.cache") as event:
                    with operation(state, "business_db", event, hit=True):
                        pass
                with tracer.span(f"req-{index}", "tool.invoke") as event:
                    with self.assertRaises(ResourceDenied):
                        with operation(state, "date_tools", event):
                            raise ResourceDenied("不应写入 Trace")
            runtime = {name: asdict(stats) for name, stats in state.resource_stats.items()}
            # 请求层预检拒绝发生在 SQL Action 之前，由根 Span 报告。
            runtime["business_db"]["requests"] += 1
            runtime["business_db"]["precheck_denied"] += 1
            self.assertEqual(tracer.summaries[-1]["resources"], runtime)
            for name, counters in runtime.items():
                total = expected.setdefault(name, {})
                for field, value in counters.items():
                    total[field] = total.get(field, 0) + value

        with TemporaryDirectory() as directory:
            path = Path(directory) / "trace.jsonl"
            self.assertTrue(tracer.export(path))
            offline = [summary for summary, _ in read_traces([path])]
        self.assertCountEqual(offline, tracer.summaries)
        self.assertEqual(statistics(offline)["resources"], expected)

    def test_unknown_resource_preserves_original_failure_without_trace_fields(self):
        state = SimpleNamespace(resource_stats={})
        event = {}
        denied = ResourceDenied("不应写入 Trace")
        with self.assertRaises(ResourceDenied) as raised:
            with operation(state, "private_resource", event):
                raise denied
        self.assertIs(raised.exception, denied)
        self.assertEqual(state.resource_stats["private_resource"].precheck_denied, 1)
        self.assertEqual(event, {})

    def test_runtime_error_uses_same_code_and_replaces_stale_success_reason(self):
        tracer = Tracer()
        error = RuntimeError("不应写入 Trace")
        decision = classify_error(error)
        with self.assertRaises(RuntimeError):
            with tracer.span("req", "request", stop_reason="SUCCESS"):
                raise error
        self.assertEqual(decision.code, "RUNTIME_ERROR")
        span = tracer.spans[-1]
        self.assertEqual(span["error_code"], decision.code)
        self.assertEqual(span["error_category"], decision.category)
        self.assertEqual(span["status"], decision.status)
        self.assertEqual(span["stop_reason"], decision.code)

    def test_only_known_exception_types_supply_business_code_and_retry(self):
        error = RuntimeError("不应写入 Trace")
        error.code = "DENIED"
        error.retryable = True
        self.assertEqual(classify_error(error).code, "RUNTIME_ERROR")
        self.assertFalse(classify_error(error).retryable)
        self.assertTrue(classify_error(AgentError(code="SQL_ERROR", retryable=True)).retryable)

    def test_dynamic_identifiers_do_not_extend_trace_protocol(self):
        self.assertEqual(sanitize_span(dict(
            agent="CustomAgent", agent_name="custom", tool_name="custom_tool",
            resource_name="sales_schema", resource_type="schema",
        )), {})
