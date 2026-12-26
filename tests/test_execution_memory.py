"""同根复用结果，不跨授权、资源、快照、行限制和请求。"""
from dataclasses import replace
from unittest.mock import patch

from datapilot_agent.action.payloads import SQLInput
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.core.state import RunState
from tests.test_team import SessionCase


class ExecutionTests(SessionCase):
    def test_scope_and_release(self):
        session = self.session()
        root = session.root_context()
        child = root.child("sql_analyst")
        state = RunState()
        action = SQLAction(self.db, session.memory).bind(state=state)
        payload = SQLInput("SELECT 1 WHERE 0", "a")
        self.assertEqual(action.run(child, payload).data.rows, ())
        session.memory.release(child)
        action.run(root.child("sql_analyst"), SQLInput(" SELECT 1 WHERE 0 ", "b"))
        self.assertEqual((state.sql_executions, state.cache_hits), (1, 1))
        first, second = session.memory.execution.candidates.values()
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(first.cache_key, second.cache_key)
        self.assertNotEqual(first.request_id, second.request_id)
        for ctx in (replace(root, snapshot_id="new"), replace(root, permission_version="v2"),
                    replace(root, conv_id="other"), session.root_context(),
                    root.child("sql_analyst", execution=replace(root.execution, max_rows=1))):
            action.run(ctx, payload)
        self.assertEqual(state.sql_executions, 6)
        session.memory.release(root)
        self.assertEqual(len(session.memory.results), 2)

    def test_running_and_error_reuse(self):
        session = self.session()
        ctx = session.root_context()
        action = SQLAction(self.db, session.memory)
        payload = SQLInput("SELECT missing", "a")
        run = self.db.execute

        def execute(*args, **kwargs):
            record, = session.memory.execution.candidates.values()
            self.assertEqual(record.status, "running")
            with self.assertRaisesRegex(RuntimeError, "执行中"):
                action.run(ctx, payload)
            return run(*args, **kwargs)

        with patch.object(self.db, "execute", side_effect=execute) as driver:
            self.assertEqual(action.run(ctx, payload).error_code, "UNKNOWN_COLUMN")
            self.assertEqual(action.run(ctx, payload).error_code, "UNKNOWN_COLUMN")
        self.assertEqual(driver.call_count, 1)
        record, = session.memory.execution.candidates.values()
        self.assertEqual((record.status, record.error_code), ("failed", "UNKNOWN_COLUMN"))
        session.memory.release(ctx)
        self.assertFalse(session.memory.results or session.memory.execution.candidates)

    def test_standalone_child_releases_its_rows(self):
        session = self.session("SELECT 1")
        ctx = session.root_context().child("sql_analyst")
        session.ask("订单数", context=ctx)
        self.assertFalse(session.memory.results or session.memory.execution.candidates)
        self.assertFalse(session.memory.conversation.recent_turns(ctx.conv_id))
