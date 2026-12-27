from contextlib import contextmanager, nullcontext
from unittest.mock import MagicMock, Mock, patch

from datapilot_agent.agents.main_agent import MainAgent, SalesTool
from datapilot_agent.agents.planner import PlannerAgent
from datapilot_agent.llm.mock_client import MockLLMClient
from datapilot_agent.qa import ChatSession
from tests.test_core_framework import DEMO
from tests.test_team import SessionCase


class TraceLifetimeTest(SessionCase):
    def test_independent_child_inside_diagnostic_span(self):
        session = self.session("SELECT 1")
        context = session.root_context().child("sql_analyst")
        with session.tracer.span("diagnostics", "request"):
            self.assertIn("| 1 |", session.ask("订单数", context=context))
            self.assertFalse(session.memory.results)
            self.assertFalse(session.memory.execution.candidates)

    def test_root_releases_once_on_success_and_observer_exception(self):
        def fail(*args):
            raise RuntimeError("observer failed")

        for observer in (None, fail):
            with self.subTest(observer=observer):
                session = self.session("SELECT 1")
                execution = session.memory.execution
                cache = {("other", "root"): object()}
                with patch.object(execution, "release", wraps=execution.release) as release:
                    if observer is None:
                        session.ask("订单数", turn_cache=cache)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "observer failed"):
                            session.ask("订单数", turn_cache=cache, observer=observer)
                self.assertEqual(release.call_count, 1)
                self.assertEqual(set(cache), {("other", "root")})
                self.assertFalse(execution.candidates)

    def test_main_siblings_share_results_without_tracing(self):
        session = self.session("SELECT 1", "SELECT 1")
        session.tracer.span = lambda *args, **kwargs: nullcontext({})
        client = Mock(provider="openai", model="main", prompt_version="main-v1",
                      model_verified=False, usage=None)
        client.complete.side_effect = [
            ({"role": "assistant", "content": ""}, [("one", "查订单数"), ("two", "统计总订单数")]),
            ({"role": "assistant", "content": "共 1 单。"}, []),
        ]
        execution = session.memory.execution
        with patch.object(execution, "release", wraps=execution.release) as release:
            result = MainAgent(client, session).receive(("查询订单总数", lambda *args: None))
        self.assertEqual(result["executions"], 1)
        self.assertEqual([item["cache_hits"] for item in result["tools"]], [0, 1])
        self.assertEqual(release.call_count, 1)
        self.assertFalse(session.memory.results)

    def test_standalone_planner_shares_results_and_releases_on_failure(self):
        for trace in (True, False):
            with self.subTest(trace=trace):
                sql = "SELECT '2025-01', 1"
                session = self.session(sql, sql, sql)
                cache = {}
                if not trace:
                    session.tracer.span = lambda *args, **kwargs: nullcontext({})
                results = []
                tool = SalesTool(session, lambda *args: None, cache=cache)
                planner = PlannerAgent(session.client, tool, tool.emit, results)
                with self.assertRaisesRegex(RuntimeError, "实付减退款与净销售额不一致"):
                    planner.receive({"start": "2025-01", "end": "2025-01", "steps": ["net", "paid", "refunds"]})
                self.assertEqual([item["cache_hits"] for item in results], [0, 1, 1])
                self.assertFalse(cache)
                self.assertFalse(session.memory.results)

    def test_release_span_failures_preserve_request_outcome(self):
        business_error = RuntimeError("observer failed")

        def fail_observer(*args):
            raise business_error

        for phase in ("create", "enter", "exit"):
            for observer in (None, fail_observer):
                with self.subTest(phase=phase, observer=observer):
                    session = self.session("SELECT 1")
                    span = session.tracer.span

                    @contextmanager
                    def broken_span():
                        if phase == "enter":
                            raise RuntimeError("private trace details")
                        yield {}
                        raise RuntimeError("private trace details")

                    def failing_span(request_id, stage, **kwargs):
                        if stage != "memory.release":
                            return span(request_id, stage, **kwargs)
                        if phase == "create":
                            raise RuntimeError("private trace details")
                        return broken_span()

                    with patch.object(session.tracer, "span", side_effect=failing_span):
                        with self.assertLogs("datapilot_agent.memory.session_memory", "WARNING") as logs:
                            if observer is None:
                                self.assertIn("| 1 |", session.ask("订单数"))
                            else:
                                with self.assertRaises(RuntimeError) as caught:
                                    session.ask("订单数", observer=observer)
                                self.assertIs(caught.exception, business_error)
                    self.assertEqual(len(logs.output), 1)
                    self.assertNotIn("private trace details", logs.output[0])
                    self.assertFalse(session.memory.results)
                    self.assertFalse(session.memory.execution.candidates)

    def test_release_span_cannot_mask_cache_cleanup_failure(self):
        session = self.session("SELECT 1")
        cleanup_error = RuntimeError("cache cleanup failed")
        release_span = MagicMock()
        release_span.__exit__.side_effect = RuntimeError("private trace details")

        with patch.object(session.memory.execution, "release", side_effect=cleanup_error):
            with self.assertLogs("datapilot_agent.memory.session_memory", "WARNING"):
                with self.assertRaises(RuntimeError) as caught:
                    session.memory.release(session.root_context(), release_span=lambda: release_span)
        self.assertIs(caught.exception, cleanup_error)
        self.assertIs(release_span.__exit__.call_args.args[-2], cleanup_error)

    def test_fixed_replay_keeps_request_id_and_releases_once(self):
        session = ChatSession(MockLLMClient(), self.db)
        execution = session.memory.execution
        with patch.object(execution, "release", wraps=execution.release) as release:
            self.assertIn("13500", session.submit(DEMO))
        self.assertEqual(release.call_count, 1)
        self.assertEqual(release.call_args.args[0].request_id, DEMO.request_id)
        self.assertFalse(session.memory.results)
