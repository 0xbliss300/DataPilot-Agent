"""SQL 会话仅装配资源明确声明的治理权限。"""
from dataclasses import replace
from unittest import TestCase

from datapilot_agent.qa import ChatSession
from datapilot_agent.resource import QueryResult, ResourceType
from datapilot_agent.resource.errors import ResourceDenied
from datapilot_agent.resource.policy import ResourcePolicy
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.resource.sqlite_db import SQLiteResource
from tests.test_team import ScriptedClient, SessionCase


class LegacyWrapper:
    def __init__(self, inner):
        self.info = inner.info
        self.inner = inner

    def execute(self, sql, *, timeout_seconds, max_rows):
        return self.inner.execute(sql, timeout_seconds=timeout_seconds, max_rows=max_rows)


class GovernedWrapper(LegacyWrapper):
    @property
    def policy(self):
        return self.inner.policy


class RecordingResource:
    info = SQLiteResource.info

    def __init__(self, policy):
        self.policy = policy
        self.calls = []

    def execute(self, sql, *, timeout_seconds, max_rows):
        self.calls.append((sql, timeout_seconds, max_rows))
        return QueryResult(("id",), ((1,),), 0)


class ResourceSessionTest(TestCase):
    def setUp(self):
        self.policy = ResourcePolicy(allowed_tables={"orders"}, allowed_columns={"orders": ("id",)},
                                     max_rows=7, timeout_seconds=.5)
        self.resource = RecordingResource(self.policy)

    def test_missing_policy_never_inherits_module_defaults_or_inner_permissions(self):
        client = ScriptedClient("SELECT id FROM orders")
        session = ChatSession(client, LegacyWrapper(self.resource))
        self.assertEqual(session.schema.tables(), [])
        self.assertEqual(session.tools.list_tools(), ())
        self.assertIsNone(session.probe_resource)
        context = session.root_context()
        with self.assertRaises(ResourceDenied):
            session.ask("查询订单", context=context)
        with self.assertRaises(ResourceDenied):
            session.root_context(agent_name="main")
        self.assertEqual(session.invoke_tool("month_offset", {"month": "2025-01", "offset": 1}).status,
                         "denied")
        self.assertEqual(client.requests, [])
        self.assertEqual(self.resource.calls, [])

    def test_policy_without_schema_derives_metadata_and_execution_limits(self):
        client = ScriptedClient("SELECT id FROM orders")
        session = ChatSession(client, GovernedWrapper(self.resource))
        self.assertEqual(session.schema.tables(), ["orders(id)"])
        self.assertEqual(session.tools.list_tools(), ())
        self.assertEqual(session.probe_resource.policy, self.policy)
        self.assertEqual((session.execution.sql_timeout, session.execution.max_rows), (.5, 7))
        self.assertIn("| 1 |", session.ask("查询订单"))
        self.assertEqual(client.requests[0].schema, ["orders(id)"])
        self.assertEqual(self.resource.calls, [("SELECT id FROM orders", .5, 7)])

    def test_conflicting_schema_is_rejected(self):
        wrapper = GovernedWrapper(self.resource)
        wrapper.schema = SchemaResource()
        with self.assertRaisesRegex(ValueError, "元数据"):
            ChatSession(ScriptedClient(), wrapper)

    def test_conflicting_execution_limits_are_rejected(self):
        wrapper = GovernedWrapper(self.resource)
        wrapper.max_rows = 100
        with self.assertRaisesRegex(ValueError, "执行限制"):
            ChatSession(ScriptedClient(), wrapper)

    def test_resource_metadata_cannot_change_after_registration(self):
        for info in (replace(SQLiteResource.info, name="other_db"),
                     replace(SQLiteResource.info, resource_type=ResourceType.PROBE)):
            with self.subTest(info=info):
                wrapper = GovernedWrapper(self.resource)
                session = ChatSession(ScriptedClient(), wrapper)
                wrapper.info = info
                with self.assertRaises(ResourceDenied):
                    session.root_context()

    def test_policy_drift_revokes_existing_tool_binding(self):
        resource = RecordingResource(ResourcePolicy(allowed_tools={"month_offset"}))
        session = ChatSession(ScriptedClient(), resource)
        self.assertEqual(session.tools.list_tools(), ("month_offset",))
        resource.policy = self.policy
        with self.assertRaisesRegex(ResourceDenied, "策略已变更"):
            session.invoke_tool("month_offset", {"month": "2025-01", "offset": 1})

    def test_role_metadata_cannot_expand_session_permissions(self):
        client = ScriptedClient()
        session = ChatSession(client, self.resource)
        session.schema.columns = SchemaResource.columns
        with self.assertRaisesRegex(ResourceDenied, "元数据授权"):
            session.ask("查询订单")
        self.assertEqual((session.last_state.stage, session.last_state.stop_reason), ("DENIED", "DENIED"))
        self.assertEqual((session.last_state.llm_calls, session.last_state.sql_executions,
                          session.last_state.probe_calls), (0, 0, 0))
        session.resource = self.resource
        with self.assertRaises(AttributeError):
            session.probe_resource.policy = ResourcePolicy()
        self.assertEqual(client.requests, [])

    def test_replacement_revokes_old_context_and_roles(self):
        client = ScriptedClient("SELECT id FROM orders")
        previous = RecordingResource(ResourcePolicy(allowed_tools={"month_offset"}))
        session = ChatSession(client, previous)
        context = session.root_context()
        memory = session.memory
        self.assertEqual(session.tools.list_tools(), ("month_offset",))
        session.resource = GovernedWrapper(self.resource)
        self.assertIsNot(session.memory, memory)
        self.assertEqual(session.schema.tables(), ["orders(id)"])
        self.assertEqual(session.tools.list_tools(), ())
        with self.assertRaisesRegex(ValueError, "会话或角色"):
            session.ask("查询订单", context=context)
        self.assertEqual(client.requests, [])
        session.resource = LegacyWrapper(self.resource)
        self.assertEqual(session.schema.tables(), [])
        self.assertIsNone(session.probe_resource)
        with self.assertRaises(ResourceDenied):
            session.ask("查询订单")
        self.assertEqual(self.resource.calls, [])


class SQLiteResourceSessionTest(SessionCase):
    def test_wrapped_sqlite_limits_model_metadata_and_candidate_queries(self):
        policy = ResourcePolicy(allowed_tables={"orders"}, allowed_columns={"orders": ("id",)})
        resource = SQLiteResource(self.path, policy=policy)
        client = ScriptedClient("SELECT id FROM orders", "SELECT paid_cents FROM orders")
        session = ChatSession(client, GovernedWrapper(resource))
        self.assertIn("| 1 |", session.ask("查询订单编号"))
        self.assertEqual(client.requests[0].schema, ["orders(id)"])
        with self.assertRaises(ValueError):
            session.ask("查询订单")
        self.assertEqual(client.requests[1].schema, ["orders(id)"])
        self.assertEqual(session.last_state.stop_reason, "DENIED")
