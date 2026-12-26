"""真实 SQLite 与 Trace 分阶段核对。"""
from tests.test_team import SessionCase, ScriptedClient
from tests.test_verification import BAD, GOOD, QUESTION
from tests.test_action_integration import MONTHLY
from datapilot_agent.action.monthly_action import reference_sql
from datapilot_agent.action.payloads import SQLInput
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.state import RunState
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource import ResourcePolicy
from datapilot_agent.resource.sqlite_db import SQLiteResource
from datapilot_agent.verification.policy import Policy


class StatsTests(SessionCase):
    def test_session_tool_trace(self):
        session = self.session()
        result = session.invoke_tool("month_offset", {"month": "2025-01", "offset": -1})
        self.assertEqual(result.data.value.month, "2024-12")
        self.assertEqual(session.tracer.summaries[-1]["resources"]["date_tools"]["handler_calls"], 1)
        self.assertEqual(session.tracer.spans[-1]["tool_calls"], 1)
        denied = session.invoke_tool("unregistered", {"private": "sensitive_value"})
        self.assertEqual(denied.status, "denied")
        self.assertEqual(session.tracer.summaries[-1]["resources"]["date_tools"]["handler_calls"], 0)
        self.assertNotIn("sensitive_value", str(session.tracer.spans))
        self.assertEqual(self.db.executions, 0)
        self.assertFalse(session.client.requests)

    def test_driver_and_probe(self):
        s = ChatSession(ScriptedClient(BAD, GOOD), self.db, policy=Policy("I"),
                        prompt_version="sql-schema-v2")
        s.ask(QUESTION)
        self.assertIn("one_to_many", str(s.client.requests[0].rules))
        summary = s.tracer.summaries[-1]["resources"]
        for name in ("business_db", "probe_db"):
            self.assertEqual(summary[name]["driver_calls"], 2)
            self.assertEqual(summary[name]["successes"], 2)
            self.assertEqual(s.last_state.resource_stats[name].driver_calls, 2)
        self.assertNotIn(BAD, str(s.tracer.spans))

    def test_cache(self):
        s = self.session(reference_sql("2025-04", "2025-03", "金额"))
        s.ask(MONTHLY)
        counts = s.tracer.summaries[-1]["resources"]["business_db"]
        self.assertEqual([counts[k] for k in ("requests", "driver_calls", "successes", "cache_hits")],
                         [2, 1, 1, 1])

    def test_precheck_denied(self):
        s = self.session("DELETE FROM orders")
        with self.assertRaises(ValueError):
            s.ask("订单数")
        stats = s.last_state.resource_stats["business_db"]
        self.assertEqual((stats.precheck_denied, stats.driver_calls, stats.successes), (1, 0, 0))
        counts = s.tracer.summaries[-1]["resources"]["business_db"]
        self.assertEqual((counts["precheck_denied"], counts["driver_calls"]), (1, 0))

    def test_policy_and_cache(self):
        limited = SQLiteResource(self.path, policy=ResourcePolicy(allowed_columns={"orders": ("day",)}))
        memory, ctx, state = AgentMemory(), AgentContext("conv", "req", "test"), RunState()
        payload = SQLInput("SELECT id FROM orders", "id")
        first = SQLAction(self.db, memory).bind(state=state)
        second = SQLAction(limited, memory).bind(state=state)
        self.assertEqual(first.run(ctx, payload).status, "success")
        self.assertEqual(second.run(ctx, payload).status, "denied")
        counts = state.resource_stats["business_db"]
        self.assertEqual((counts.driver_calls, counts.execution_denied, counts.cache_hits), (2, 1, 0))

    def test_restricted_prompt_and_precheck(self):
        limited = SQLiteResource(self.path, policy=ResourcePolicy(allowed_tables={"orders"}))
        s = ChatSession(ScriptedClient("SELECT cents FROM refunds"), limited)
        with self.assertRaises(ValueError):
            s.ask("订单数")
        self.assertEqual(s.client.requests[0].schema, ["orders(id,day,paid_cents)"])
        self.assertEqual(s.last_state.sql_executions, 0)
        self.assertEqual(limited.executions, 0)

    def test_empty_and_overflow(self):
        limited = SQLiteResource(self.path, max_rows=1)
        s = ChatSession(ScriptedClient("SELECT id FROM orders WHERE 0", "SELECT id FROM orders"), limited)
        s.ask("订单数")
        self.assertEqual(s.last_state.resource_stats["business_db"].successes, 1)
        with self.assertRaises(ValueError):
            s.ask("订单数")
        counts = s.last_state.resource_stats["business_db"]
        self.assertEqual((counts.requests, counts.driver_calls, counts.successes, counts.errors), (1, 1, 0, 1))
