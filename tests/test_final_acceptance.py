"""跨主模型、SQL、记忆与统计的最终验收。"""
from types import SimpleNamespace
from datetime import date
from unittest.mock import Mock

from datapilot_agent.action.monthly_action import period_sql
from datapilot_agent.action.results import SalesQueryResult
from datapilot_agent.action.sales_actions import SalesQueryAction
from datapilot_agent.agents.planner import complete
from datapilot_agent.memory.evidence import Intent, request_intent, scope_from
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.core.agent_runtime import AgentRuntime
from datapilot_agent.core.context import AgentContext
from tests import test_main_agent as fixture
from tests.test_team import APR_COUNT as WRONG, MAR_COUNT as COUNT, SessionCase

QUESTION = "2025年3月订单数"


class FinalAcceptance(SessionCase):
    build = fixture.MainTest.build

    def test_mixed_requires_data(self):
        for question in ("2025年3月订单数怎么计算，实际是多少？", "退款金额是什么，4 月退了多少？"):
            chats = self.build(["一共999单"])
            result = chats.ask("", question, True)
            self.assertNotIn("999", result["reply"])
            self.assertEqual(result["executions"], 0)

    def test_wrong_month_not_committed(self):
        chats = self.build([[fixture.call(QUESTION)], "一单"], WRONG, WRONG, WRONG)
        result = chats.ask("", QUESTION, True)
        session, _ = chats.sessions[result["session"]]
        self.assertIsNone(session.memory.business.get_confirmed(session.conv_id))
        self.assertNotEqual(session.last_state.stop_reason, "SUCCESS")

    def test_duplicate_and_conflicting_scalars(self):
        for second, expected in (("SELECT 2", "| 2 |"), ("SELECT 3", "冲突")):
            chats = self.build([[fixture.call(QUESTION), fixture.call("查询"+QUESTION, "b")],
                                "一共有999单"], "SELECT 2", second)
            result = chats.ask("", QUESTION, True)
            self.assertIn(expected, result["reply"])
            self.assertNotIn("999", result["reply"])

    def test_timeout_usage(self):
        context = AgentContext("c", "r", provider="openai", model_version="test", llm_timeout=1)
        def late(*args, **kwargs):
            nonlocal now
            now = 2
        client = SimpleNamespace(model="test", last_usage=(10, 20), complete=late)
        agent = SimpleNamespace(context=context, client=client, thinking=late)
        for main in (True, False):
            now, event = 0, {}
            with self.assertRaises(TimeoutError):
                if main:
                    complete(client, [], context, lambda: now, event, tools=True, client_prompt="main-v1")
                else:
                    AgentRuntime.run_thinking(agent, None, clock=lambda: now, event=event, on_start=lambda _: None)
            self.assertTrue(event["executed"])
            self.assertEqual((event["input_tokens"], event["output_tokens"]), (None, None))

    def test_concept_data_and_mixed(self):
        ctx = AgentContext("c", "r", "test")
        for text, intent in (("净销售额如何计算？", Intent.CONCEPT),
                             ("2025年3月实付金额是多少？", Intent.DATA),
                             ("解释一下退款金额的含义", Intent.CONCEPT),
                             ("退款金额是什么，4 月退了多少？", Intent.MIXED),
                             ("你好", Intent.OTHER)):
            self.assertEqual(request_intent(text, scope_from(text, ctx)), intent, text)

    def test_mixed_real_query_uses_result(self):
        chats = self.build([[fixture.call(QUESTION)], "共999单"], COUNT)
        result = chats.ask("", QUESTION + "怎么计算，实际是多少？", True)
        self.assertIn("| 2 |", result["reply"])
        self.assertNotIn("999", result["reply"])

    def test_revision_uses_original_request_and_new_candidate(self):
        for bad in (WRONG, COUNT.replace("COUNT(*)", "SUM(paid_cents)"),
                    COUNT.replace("COUNT(*)", "COUNT(*) + 100"),
                    COUNT.replace("2025-04-01", "2025-04-02"),
                    COUNT.replace("2025-04-01", "2025-03-31")):
            with self.subTest(bad=bad):
                s = self.session(bad, COUNT)
                self.assertIn("| 2 |", s.ask(QUESTION))
                self.assertEqual(s.last_state.llm_calls, 2)
                self.assertEqual(s.client.requests[-1].feedback["code"], "METRIC_MISMATCH")
                self.assertTrue(s.last_state.evidence_verified)
                self.assertEqual(s.memory.business.get_confirmed(s.conv_id).target.month, "2025-03")

    def test_incomplete_amount_and_dimension_fail_closed(self):
        paid = COUNT.replace("COUNT(*)", "SUM(paid_cents)")
        for text, bad in (("2025年3月净销售额", paid), ("按日统计" + QUESTION, COUNT)):
            s = self.session(bad, budget=1)
            with self.assertRaises(ValueError):
                s.ask(text)
            self.assertIsNone(s.memory.business.get_confirmed(s.conv_id))

    def test_evidence_fallback_uses_shared_cache_and_releases(self):
        alternate = COUNT.replace("COUNT(*)", "COUNT(id) AS total")
        chats = self.build([[fixture.call(QUESTION), fixture.call("查询"+QUESTION, "b")], "999"],
                           alternate, alternate)
        result = chats.ask("", QUESTION, True)
        s, _ = chats.sessions[result["session"]]
        self.assertIn("| 2 |", result["reply"])
        self.assertEqual(result["executions"], 2)
        self.assertEqual(result["tools"][1]["cache_hits"], 2)
        self.assertTrue(result["tools"][0]["attempts"][1]["verification"])
        self.assertEqual(result["tools"][0]["table"]["columns"], ("total",))
        self.assertFalse(s.memory.results)
        root = s.tracer.spans[-1]
        self.assertEqual((root["sql_calls"], root["cache_hits"]), (2, 2))

    def test_unverified_does_not_replace_confirmed(self):
        s = self.session(COUNT, "SELECT 1")
        s.ask(QUESTION)
        original = s.memory.business.get_confirmed(s.conv_id)
        self.assertIn("未充分核验", s.ask("2025年4月订单数"))
        self.assertIs(s.memory.business.get_confirmed(s.conv_id), original)
        self.assertFalse(s.last_state.evidence_verified)

    def test_separate_metrics_are_rendered_from_matching_rows(self):
        paid = COUNT.replace("COUNT(*)", "SUM(paid_cents)")
        chats = self.build([[fixture.call(QUESTION), fixture.call("2025年3月实付金额", "b")],
                            "共999单，999元"], COUNT, paid)
        result = chats.ask("", QUESTION + "和实付金额", True)
        self.assertIn("| 2 |", result["reply"])
        self.assertIn("| 15000 |", result["reply"])
        self.assertNotIn("999", result["reply"])

    def test_monthly_plan_verifies_the_actual_metric(self):
        query = period_sql("订单数", date(2025, 3, 1), date(2025, 5, 1), ("月份",))
        chats = self.build([fixture.MainTest.plan(self, ["orders"])],
                           query.replace("COUNT(*)", "SUM(o.paid_cents)"), query)
        result = chats.ask("", "按月统计2025年3月至4月订单数", True)
        self.assertEqual(result["calls"], 2)
        self.assertIn("3 单", result["reply"])
        self.assertNotIn("未充分核验", result["reply"])

    def test_tool_contract_and_restricted_schema(self):
        self.assertFalse(SchemaResource({"orders": ("id", "day")}).supports_full_sales)
        with self.assertRaises(TypeError):
            SalesQueryAction(Mock(return_value={})).run(None, "订单数")
        with self.assertRaises(ValueError):
            SalesQueryResult("订单数", "失败", "UNKNOWN")
        with self.assertRaises(ValueError):
            SalesQueryResult("订单数", "完成", "SUCCESS", calls=-1)

    def test_alias_and_iso_period_use_the_same_guard(self):
        s = self.session(WRONG, COUNT)
        self.assertIn("| 2 |", s.ask("查2025-03订单量"))
        self.assertTrue(s.last_state.evidence_verified)
        self.assertEqual(s.last_state.llm_calls, 2)

    def test_same_value_wrong_month_and_zero(self):
        s = self.session("SELECT COUNT(*) FROM orders WHERE day >= '2025-01-01' AND day < '2025-02-01'",
                         "SELECT COUNT(*) FROM orders WHERE day >= '2025-02-01' AND day < '2025-03-01'")
        self.assertIn("| 0 |", s.ask("2025年2月订单数"))
        self.assertEqual(s.last_state.llm_calls, 2)
        self.assertTrue(s.last_state.evidence_verified)
