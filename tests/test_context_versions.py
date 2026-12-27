"""验证上下文版本绑定实际资源及授权，并且安全进入追踪。"""
from contextlib import closing
from dataclasses import replace
import sqlite3
from unittest.mock import patch

from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.policy import ResourcePolicy
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize
from tests.test_team import ScriptedClient, SessionCase


class ContextVersionTests(SessionCase):
    def test_equivalent_resources_share_versions_and_distinct_resources_do_not(self):
        base = self.session().root_context()
        equivalent = ChatSession(ScriptedClient(), SQLiteResource(self.path)).root_context()
        self.assertEqual(base.snapshot_id, equivalent.snapshot_id)
        self.assertEqual(base.permission_version, equivalent.permission_version)

        path = self.path.with_name("second.db")
        initialize(path)
        other = ChatSession(ScriptedClient(), SQLiteResource(path)).root_context()
        self.assertNotEqual(base.snapshot_id, other.snapshot_id)
        self.assertEqual(base.permission_version, other.permission_version)

        narrowed = SQLiteResource(self.path, policy=ResourcePolicy(allowed_functions={"count"}))
        restricted = ChatSession(ScriptedClient(), narrowed).root_context()
        self.assertEqual(base.snapshot_id, restricted.snapshot_id)
        self.assertNotEqual(base.permission_version, restricted.permission_version)

    def test_explicit_version_is_opaque_and_propagates_to_child_and_traces(self):
        version = "secret-customer-snapshot-2026"
        session = ChatSession(ScriptedClient("SELECT 1"), SQLiteResource(self.path, data_version=version))
        ctx = session.root_context()
        different = ChatSession(ScriptedClient(), SQLiteResource(self.path, data_version="next"))
        self.assertNotEqual(ctx.snapshot_id, different.root_context().snapshot_id)
        child = ctx.child("sql_analyst")
        self.assertIn("| 1 |", session.ask("订单数", context=child))
        self.assertEqual(child.snapshot_id, ctx.snapshot_id)
        self.assertEqual(child.permission_version, ctx.permission_version)
        spans = session.tracer.spans
        root = spans[-1]
        self.assertEqual(root["snapshot_id"], ctx.snapshot_id)
        self.assertEqual(root["permission_version"], ctx.permission_version)
        self.assertNotIn(version, str(spans))
        self.assertNotIn(self.path.name, str(spans))

    def test_forged_or_stale_versions_are_rejected_before_model_call(self):
        session = self.session("SELECT 1")
        ctx = session.root_context()
        for field in ("snapshot_id", "permission_version"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "资源快照或授权版本"):
                session.ask("订单数", context=replace(ctx, **{field: "forged"}))

        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO orders VALUES (4,'2025-04-01',1000)")
        refreshed = session.root_context()
        self.assertNotEqual(refreshed.snapshot_id, ctx.snapshot_id)
        with self.assertRaisesRegex(ValueError, "资源快照或授权版本"):
            session.ask("订单数", context=ctx)
        self.assertEqual(session.client.requests, [])
        self.assertIsNone(session.last_state)
        self.assertIn("| 1 |", session.ask("订单数", context=refreshed))

    def test_unknown_resources_are_isolated(self):
        class LegacyResource:
            info = SQLiteResource.info

            def execute(self, sql, *, timeout_seconds, max_rows):
                raise AssertionError("只验证装配，不应执行查询")

        resource = LegacyResource()
        left = ChatSession(ScriptedClient(), resource)
        right = ChatSession(ScriptedClient(), resource)
        first, second = left.root_context(), right.root_context()
        self.assertNotEqual(first.snapshot_id, second.snapshot_id)
        self.assertNotEqual(first.permission_version, second.permission_version)
        self.assertEqual(left.root_context().snapshot_id, first.snapshot_id)
        left.resource = LegacyResource()
        self.assertNotEqual(left.root_context().snapshot_id, first.snapshot_id)

    def test_wal_commit_changes_snapshot_before_checkpoint(self):
        session = self.session()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            before = session.root_context().snapshot_id
            with db:
                db.execute("UPDATE orders SET paid_cents = 10001 WHERE id = 1")
            after = session.root_context().snapshot_id
            self.assertNotEqual(before, after)
            self.assertEqual(session.root_context().snapshot_id, after)

    def test_snapshot_read_failure_hides_path(self):
        session = self.session()
        with patch("pathlib.Path.open", side_effect=PermissionError(str(self.path))):
            with self.assertRaisesRegex(RuntimeError, "^无法读取数据快照版本$") as error:
                session.root_context()
        self.assertTrue(error.exception.__suppress_context__)

    def test_standalone_tool_has_its_own_versions_and_needs_no_database(self):
        missing_path = self.path.with_name("missing.db")
        session = ChatSession(ScriptedClient(), SQLiteResource(missing_path))
        output = session.invoke_tool("month_offset", {"month": "2025-01", "offset": -1})
        self.assertEqual(output.data.value.month, "2024-12")
        with self.assertRaisesRegex(RuntimeError, "无法读取数据快照版本"):
            session.ask("订单数")

        session = self.session()
        tool_context = session.root_context(agent_name="tool")
        with self.assertRaisesRegex(ValueError, "资源快照或授权版本"):
            session.ask("订单数", context=replace(tool_context, agent_name="sql_analyst"))
        self.assertEqual(session.client.requests, [])
