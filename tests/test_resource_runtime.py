"""直接 SQL 流程必须与会话入口遵守同一套资源授权。"""
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.agents.sql_analyst import SQLAnalystAgent
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import PermissionGuardMiddleware
from datapilot_agent.core.state import RunState
from datapilot_agent.core.team import SQLWorkflowConfig
from datapilot_agent.llm.contracts import GenerateSQLResponse
from datapilot_agent.llm.mock_client import DEMO
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.resource.policy import ResourcePolicy
from datapilot_agent.resource.probe import ProbeResource
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.resource.sqlite_db import SQLiteResource
from datapilot_agent.resource.types import QueryResult
from datapilot_agent.verification.probe import check


class PolicyOnlySQL:
    info = SQLiteResource.info
    policy = ResourcePolicy(allowed_columns={"orders": ("id", "day")}, allowed_functions={"count"},
                            max_rows=3, timeout_seconds=.25)

    def __init__(self):
        self.execute = Mock(return_value=QueryResult(("v",), ((1,),), 0))


class ResourceRuntimeTest(unittest.TestCase):
    def analyst(self, resource, *middleware, probe_resource=None):
        memory = AgentMemory()
        client = Mock()
        client.generate.return_value = GenerateSQLResponse(DEMO.request_id, DEMO.model_version, "SELECT 1")
        return SQLAnalystAgent().bind(
            AgentContext("conv", DEMO.request_id, DEMO.model_version), memory, client,
            SQLAction(resource, memory), RenderAction(), *middleware,
            workflow_config=SQLWorkflowConfig(probe_resource=probe_resource),
        ).build()

    def restricted_request(self, resource, question):
        schema = SchemaResource(resource.policy.allowed_columns)
        return replace(DEMO, question=question, schema=schema.tables(), rules=list(schema.rules))

    def test_direct_analyst_rejects_expanded_schema_before_model(self):
        resource = PolicyOnlySQL()
        analyst = self.analyst(resource)
        with self.assertRaises(ValueError):
            analyst.receive(replace(DEMO, question="查看数据", rules=list(SchemaResource.rules)))
        analyst.client.generate.assert_not_called()
        resource.execute.assert_not_called()

    def test_schema_without_policy_does_not_authorize_direct_analyst(self):
        resource = SimpleNamespace(info=SQLiteResource.info, schema=SchemaResource(), execute=Mock())
        analyst = self.analyst(resource)
        with self.assertRaises(ValueError):
            analyst.receive(DEMO)
        analyst.client.generate.assert_not_called()
        resource.execute.assert_not_called()

    def test_direct_analyst_checks_business_conditions_against_policy_only_metadata(self):
        resource = PolicyOnlySQL()
        analyst = self.analyst(resource)
        request = self.restricted_request(resource, DEMO.question)
        with self.assertRaises(ValueError):
            analyst.receive(request)
        analyst.client.generate.assert_not_called()
        resource.execute.assert_not_called()

    def test_direct_analyst_passes_policy_limits_to_resource(self):
        resource = PolicyOnlySQL()
        analyst = self.analyst(resource)
        analyst.receive(self.restricted_request(resource, "查看数据"))
        resource.execute.assert_called_once_with("SELECT 1", max_rows=3, timeout_seconds=.25)

    def test_direct_analyst_rejects_broader_explicit_probe(self):
        resource = PolicyOnlySQL()
        analyst = self.analyst(resource, probe_resource=ProbeResource())
        with self.assertRaises(ValueError):
            analyst.receive(self.restricted_request(resource, "查看数据"))
        analyst.client.generate.assert_not_called()
        resource.execute.assert_not_called()

    def test_direct_analyst_prechecks_resource_tables_and_functions(self):
        guard = PermissionGuardMiddleware()
        for middleware in ((), (guard,)):
            for sql in ("SELECT cents FROM refunds", "SELECT sum(id) FROM orders"):
                with self.subTest(middleware=bool(middleware), sql=sql):
                    resource = PolicyOnlySQL()
                    analyst = self.analyst(resource, *middleware)
                    analyst.client.generate.return_value = GenerateSQLResponse(DEMO.request_id, DEMO.model_version, sql)
                    with self.assertRaises(ValueError):
                        analyst.receive(self.restricted_request(resource, "查看数据"))
                    resource.execute.assert_not_called()
        self.assertIsNone(guard.policy)

    def test_probe_check_without_explicit_resource_skips_snapshots(self):
        state = RunState()
        self.assertEqual(check("SELECT 1", date(2025, 3, 1), state), "not_applicable")
        self.assertEqual(state.probe_calls, 0)
