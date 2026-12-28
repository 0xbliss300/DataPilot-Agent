"""Day05 协议和业务判分离线回归。"""
import json
from dataclasses import replace
from pathlib import Path
import sys
from unittest.mock import patch

import httpx

from datapilot_agent.llm.chat import ChatClient
from datapilot_agent.llm.contracts import GenerateSQLRequest
from datapilot_agent.llm.errors import ModelServiceError
from datapilot_agent.llm.rl_http_client import RLHttpClient
from datapilot_agent.llm.vllm_client import VLLMClient
from tests.test_team import SessionCase

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"scripts"), *sys.path]):
    import day05


class ServingTest(SessionCase):
    request = GenerateSQLRequest("a", "sft-v3-e2", "sqlite", "订单数", ["orders(id)"], ["只读"])

    def test_native(self):
        def handle(req):
            self.assertEqual(req.url.path, "/v1/sql/generate")
            self.assertEqual(json.loads(req.content)["request_id"], "a")
            return httpx.Response(200, json=data)

        client = RLHttpClient(self.request.model_version, transport=httpx.MockTransport(handle))
        good = dict(request_id="a", model_version=client.model, sql="SELECT 2", finish_reason="stop")
        data = good
        self.assertEqual(client.generate(self.request).sql, "SELECT 2")
        for bad in (dict(request_id="b"), dict(model_version="other"), dict(finish_reason="length"),
                    dict(source="mock"), dict(sql=" "), dict(extra=1)):
            data = good | bad
            with self.assertRaises(ModelServiceError):
                client.generate(self.request)
            self.assertFalse(client.model_verified)

    def test_chat_protocol(self):
        def handle(req):
            body = json.loads(req.content)
            self.assertEqual(req.url.path, "/v1/chat/completions")
            self.assertEqual((body["temperature"], body["max_tokens"]), (0, 256))
            self.assertIn("UNKNOWN_COLUMN", body["messages"][0]["content"])
            return httpx.Response(200, json=response)

        model = self.request.model_version
        client = VLLMClient(model, transport=httpx.MockTransport(handle))
        req = replace(self.request, attempt=2, feedback={"code": "UNKNOWN_COLUMN"})
        good = dict(model=model, choices=[dict(finish_reason="stop", message=dict(content="SELECT 1"))])
        response = good
        self.assertEqual(client.generate(req).sql, "SELECT 1")
        for response in ({"choices": good["choices"]}, good | dict(model="other"),
                         good | dict(choices=[dict(finish_reason="length", message=dict(content="SELECT"))])):
            with self.assertRaises(ModelServiceError):
                client.generate(req)

    def test_loopback_and_config(self):
        for provider, cls in (("rl", RLHttpClient), ("vllm", VLLMClient)):
            with self.assertRaises(ValueError):
                cls("m", "https://external.invalid/v1")
            self.assertIsInstance(ChatClient.from_env(self.path.parent/".env", provider=provider, model="m"), cls)

    def test_parity_rejects_template_drift(self):
        with self.assertRaises(ValueError):
            list(day05.parity(VLLMClient("m"), self.db, [dict(prompt="wrong")]*5))

    def test_empty_and_failure_are_distinct(self):
        self.assertEqual(day05.execute(self.db, "SELECT id FROM orders WHERE 0").rows, ())
        self.assertIsNone(day05.execute(self.db, "SELECT missing FROM orders"))
        self.assertIsNone(day05.execute(self.db, "DELETE FROM orders"))

    def test_same_invalid_sql_is_not_execution_parity(self):
        client = VLLMClient("m")
        refs = []
        for key, q, _ in day05.CASES:
            req = GenerateSQLRequest(key, "m", "sqlite", day05.question(key, q),
                                     day05.SCHEMA, day05.RULES)
            refs.append(dict(prompt=client.local_prompt(req), tokens=1, finish="stop",
                             raw="SELECT missing FROM orders"))
        from datapilot_agent.llm.contracts import GenerateSQLResponse
        response = GenerateSQLResponse("id", "m", refs[0]["raw"])
        with patch.object(client, "generate", return_value=response):
            rows = list(day05.parity(client, self.db, refs))
        self.assertTrue(all(r["sql_match"] and not r["result_match"] for r in rows))

    def test_budget_replay_has_common_first_outputs(self):
        from datapilot_agent.llm.contracts import GenerateSQLResponse
        from datapilot_agent.llm.mock_client import QUERY_B
        client = VLLMClient("m")

        def answer(req):
            sql = QUERY_B
            if "4月" in req.question:
                sql = sql.replace("04-01", "05-01").replace("03-01", "04-01")
            return GenerateSQLResponse(req.request_id, "m", sql, source="vllm")

        with patch.object(client, "generate", side_effect=answer) as generate:
            report = day05.study(client, self.db)
        self.assertEqual(generate.call_count, 8)
        self.assertTrue(report["equal_budget"])
        self.assertEqual([g["reviewed"] for g in report["groups"].values()], [0, 2, 2])
