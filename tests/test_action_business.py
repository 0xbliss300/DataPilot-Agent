"""校验单次动作的运行状态、业务结论和请求隔离。"""
import unittest
from unittest.mock import Mock, patch

from datapilot_agent.action.payloads import SQLInput, VerifyInput
from datapilot_agent.action.results import QueryResult
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.action.verify_action import VerifyAction
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.state import RunState
from datapilot_agent.llm.contracts import GenerateSQLRequest
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.resource.base import QueryDenied, QueryError
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.verification.policy import Policy


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.ctx = AgentContext("conv", "req", "test")

    def test_cache_failures_and_request_binding(self):
        resource = Mock(spec=["execute"])
        resource.execute.side_effect = [QueryDenied("拒绝"), QueryError("no such column: private")]
        template = SQLAction(resource, AgentMemory())
        first, second = RunState(), RunState()
        action = template.bind(state=first)
        payload = SQLInput("SELECT x", "a")
        denied = action.run(self.ctx, payload)
        self.assertEqual(denied.status, "denied")
        self.assertIs(action.run(self.ctx, SQLInput(" SELECT x ", "b")), denied)
        other = AgentContext("conv", "other", "test")
        error = template.bind(state=second).run(other, payload)
        self.assertEqual(error.error_code, "UNKNOWN_COLUMN")
        self.assertTrue(error.retryable)
        self.assertNotIn("private", error.message)
        self.assertEqual((first.sql_executions, first.cache_hits), (1, 1))
        self.assertEqual((second.sql_executions, second.cache_hits), (1, 0))

    def test_revision_and_probe_failure(self):
        request = GenerateSQLRequest("req", "test", "sqlite", "2025年4月净销售额",
                                     list(SchemaResource.tables()), list(SchemaResource.rules))
        payload = VerifyInput(request, "SELECT 1", QueryResult(("v",), ((1,),), 0), "c", "item")
        action = VerifyAction(RunState(), Policy("I", threshold=0))
        with patch("datapilot_agent.verification.probe.check", return_value="DUPLICATED_ORDER_AMOUNT"):
            output = action.run(self.ctx, payload)
        self.assertEqual((output.status, output.data.verdict), ("success", "revise"))
        with patch("datapilot_agent.verification.probe.check", side_effect=ValueError):
            failure = action.run(self.ctx, payload)
        self.assertEqual((failure.status, failure.data.verdict), ("failed", "error"))
        self.assertEqual(failure.warning_codes, ("PROBE_ERROR",))
