from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
import jsonschema
from datapilot_agent.action.render_action import RenderAction
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.agents.sql_analyst import SQLAnalystAgent
from datapilot_agent.agents.user_proxy import UserProxyAgent
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import TracingMiddleware
from datapilot_agent.llm.mock_client import DEMO, MockLLMClient, QUERY_B
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize
from datapilot_agent.tracer.tracer import Tracer


# 固定协议样例独立于运行时代码，避免 Mock 和测试同时随字段变化。
CONTRACTS = Path(__file__).resolve().parents[1] / "contracts" / "v1"


def _read_contract(name):
    return json.loads((CONTRACTS / f"{name}.json").read_text(encoding="utf8"))


class DemoTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "demo.db"
        initialize(path)
        self.db = SQLiteResource(path)
        self.memory = AgentMemory()
        self.tracer = Tracer()
        self.action = SQLAction(self.db, self.memory)

    def ask(self, conv, client):
        context = AgentContext(conv, DEMO.request_id, "mock")
        agent = SQLAnalystAgent().bind(context, self.memory, client, self.action,
                                       RenderAction(), TracingMiddleware(self.tracer)).build()
        return UserProxyAgent(agent).receive(DEMO)

    def test_two_sessions(self):
        for conv in ("a", "a", "b"):
            self.assertIn("13500", self.ask(conv, MockLLMClient()).content)
        self.assertEqual(self.db.executions, 2)
        self.assertEqual([len(self.memory.history[k]) for k in ("a", "b")], [4, 2])
        self.assertNotIn("SELECT", json.dumps(self.tracer.spans))
        self.assertEqual(sum(s["stage"] == "attempt" for s in self.tracer.spans), 3)
        self.assertEqual(sum(s["stage"] == "sql.cache" for s in self.tracer.spans), 1)

    def test_rejected_before_execution(self):
        client = Mock()
        good = MockLLMClient().generate(DEMO)
        for patch in (dict(finish_reason="length"), dict(request_id="bad"),
                      dict(model_version="base"), dict(sql="DELETE FROM orders")):
            client.generate.return_value = replace(good, **patch)
            with self.assertRaises(ValueError):
                self.ask("a", client)
        self.assertEqual(self.db.executions, 0)

    def test_contract(self):
        for name in ("request", "response", "error"):
            with self.subTest(name=name):
                jsonschema.validate(_read_contract(name), _read_contract(f"{name}.schema"))
        self.assertEqual(_read_contract("request"), asdict(DEMO))
        self.assertEqual(_read_contract("response"), asdict(MockLLMClient().generate(DEMO)))
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(dict(_read_contract("request"), attempt=2), _read_contract("request.schema"))

    def test_contract_retry_and_invalid_responses(self):
        feedback = dict(previous_sql="SELECT missing", code="UNKNOWN_COLUMN", hint="请核对授权字段名")
        retry = replace(DEMO, attempt=2, feedback=feedback)
        jsonschema.validate(asdict(retry), _read_contract("request.schema"))
        for name, payload in (
            ("request", asdict(replace(DEMO, feedback=feedback))),
            ("response", asdict(replace(MockLLMClient().generate(DEMO), finish_reason="length"))),
            ("error", dict(request_id=DEMO.request_id, code="UNRECOGNIZED")),
        ):
            with self.subTest(name=name), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(payload, _read_contract(f"{name}.schema"))

    def test_review_loop_and_budget(self):
        from datapilot_agent.core.message import AgentReviewInfo
        for budget, expected, error in [(1, 1, ValueError), (3, 2, RuntimeError)]:
            client = Mock()
            client.generate.return_value = MockLLMClient().generate(DEMO)
            context = AgentContext(str(budget), DEMO.request_id, "mock", budget)
            analyst = SQLAnalystAgent().bind(context, self.memory, client, self.action,
                                            RenderAction()).build()
            analyst.review = Mock(return_value=AgentReviewInfo(False, "CHECK"))
            with self.assertRaises(error):
                analyst.receive(DEMO)
            self.assertEqual(client.generate.call_count, expected)
        self.assertEqual(self.db.executions, 2)
