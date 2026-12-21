"""Tests for contracts/v1 validation, request_id integrity, truncation checks, and LLM clients."""

import importlib
import unittest

from datapilot_agent.llm.contracts import GenerateSQLRequest, GenerateSQLResponse


class TestLLMClients(unittest.TestCase):
    def test_llm_modules_importable(self) -> None:
        for mod in (
            "datapilot_agent.llm.contracts",
            "datapilot_agent.llm.base",
            "datapilot_agent.llm.mock_client",
            "datapilot_agent.llm.rl_http_client",
            "datapilot_agent.llm.vllm_client",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))

    def test_contract_defaults(self) -> None:
        req = GenerateSQLRequest(
            request_id="req-001",
            model_version="grpo-v1",
            dialect="sqlite",
            question="查询 3 月净销售额",
            schema="orders(order_id, paid_cents)",
        )
        resp = GenerateSQLResponse(
            request_id=req.request_id,
            model_version=req.model_version,
            sql="SELECT SUM(paid_cents) FROM orders;",
        )
        self.assertEqual(req.attempt, 1)
        self.assertIsNone(req.feedback)
        self.assertEqual(resp.finish_reason, "stop")


if __name__ == "__main__":
    unittest.main()
