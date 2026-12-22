"""Smoke tests verifying all layered package modules and core contracts."""

import importlib
import unittest

from datapilot_agent import __version__
from datapilot_agent.llm.contracts import GenerateSQLRequest, GenerateSQLResponse

MODULES = [
    "datapilot_agent",
    "datapilot_agent.core",
    "datapilot_agent.core.context",
    "datapilot_agent.core.message",
    "datapilot_agent.core.middleware",
    "datapilot_agent.core.agent",
    "datapilot_agent.core.base_agent",
    "datapilot_agent.core.team",
    "datapilot_agent.action",
    "datapilot_agent.action.base",
    "datapilot_agent.action.clarify_action",
    "datapilot_agent.action.sql_action",
    "datapilot_agent.action.verify_action",
    "datapilot_agent.action.render_action",
    "datapilot_agent.resource",
    "datapilot_agent.resource.base",
    "datapilot_agent.resource.sqlite_db",
    "datapilot_agent.resource.tool",
    "datapilot_agent.memory",
    "datapilot_agent.memory.session_memory",
    "datapilot_agent.tracer",
    "datapilot_agent.tracer.tracer",
    "datapilot_agent.llm",
    "datapilot_agent.llm.contracts",
    "datapilot_agent.llm.base",
    "datapilot_agent.llm.mock_client",
    "datapilot_agent.llm.rl_http_client",
    "datapilot_agent.llm.vllm_client",
    "datapilot_agent.verification",
    "datapilot_agent.verification.risk",
    "datapilot_agent.verification.probe",
    "datapilot_agent.verification.policy",
    "datapilot_agent.agents",
    "datapilot_agent.agents.user_proxy",
    "datapilot_agent.agents.clarifier",
    "datapilot_agent.agents.sql_analyst",
    "datapilot_agent.agents.verifier",
]


class TestScaffoldSmoke(unittest.TestCase):
    def test_version(self) -> None:
        self.assertEqual(__version__, "0.1.0")

    def test_all_modules_importable(self) -> None:
        for mod in MODULES:
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))

    def test_contract_dataclasses(self) -> None:
        req = GenerateSQLRequest(
            request_id="req-001",
            model_version="grpo-v1",
            dialect="sqlite",
            question="上月净销售额最高的品类",
            schema=["orders(id, category, amount)"],
        )
        resp = GenerateSQLResponse(
            request_id=req.request_id,
            model_version=req.model_version,
            sql="SELECT category, SUM(amount) FROM orders GROUP BY category;",
        )
        self.assertEqual(resp.request_id, "req-001")
        self.assertEqual(req.attempt, 1)


if __name__ == "__main__":
    unittest.main()
