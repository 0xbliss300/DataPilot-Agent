"""入口联调，脚本客户端不访问外部模型。"""
from unittest.mock import patch

from datapilot_agent.agents.main_agent import MainAgent
from datapilot_agent.qa import ChatSession, online_settings
from datapilot_agent.web import Conversations
from tests.test_core_framework import FakeClock
from tests.test_team import SessionCase, ScriptedClient


class Main:
    provider, model, prompt_version = "openai", "assistant", "main-v1"

    def __init__(self, respond):
        self.respond = respond

    def complete(self, messages, *, tools, timeout):
        return self.respond(timeout)


class EntryTest(SessionCase):
    def test_expired_direct_answer(self):
        clock = FakeClock()

        def respond(timeout):
            self.assertEqual(timeout, 2)
            clock.advance(2)
            return {"content": "迟到"}, []

        session = ChatSession(ScriptedClient(), self.db, request_timeout=2, clock=clock)
        agent = MainAgent(Main(respond), session)
        result = agent.receive(("你好", lambda *_: None))
        self.assertNotIn("迟到", result["reply"])
        self.assertEqual(agent.history, [])
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "TIMEOUT")

    def test_planned_revision_lineage(self):
        plan = {"start": "2025-03", "end": "2025-03", "steps": ["orders", "paid"]}
        client = ScriptedClient("SELECT missing", "SELECT '2025-03',2", "SELECT '2025-03',13500")
        client.provider = "local"
        session = ChatSession(client, self.db)
        agent = MainAgent(Main(lambda _: ({}, [("plan", plan)])), session)
        result = agent.receive(("三月分析", lambda *_: None))
        self.assertEqual(result["calls"], 3)
        spans = session.tracer.spans
        root = spans[-1]
        planner = next(s for s in spans if s["stage"] == "planner.run")
        main = next(s for s in spans if s["stage"] == "main.generate")
        self.assertEqual({s["root_request_id"] for s in spans}, {root["request_id"]})
        for s in (planner, main):
            self.assertEqual(s["parent_request_id"], root["request_id"])
        sql = [s for s in spans if s["stage"] == "sql.request"]
        self.assertEqual(len({s["request_id"] for s in [root, main, planner, *sql]}), 5)
        self.assertEqual({s["parent_request_id"] for s in sql}, {planner["request_id"]})
        self.assertEqual([r.request_id for r in client.requests],
                         [sql[0]["request_id"], sql[0]["request_id"], sql[1]["request_id"]])

    def test_online_config_and_web(self):
        root = self.path.parent
        settings = root / "configs"
        settings.mkdir()
        (settings / "default.yaml").write_text(
            "request_timeout: 7\nexecution: {max_rows: 8, timeout_seconds: 1}\n", encoding="utf8")
        (root / ".env").write_text(
            "LLM_PROVIDER=local\nLOCAL_MODEL=sql-local\nDATAPILOT_REQUEST_TIMEOUT=6\n"
            "DATAPILOT_STRATEGY=I\nDATAPILOT_MAX_ROWS=5\n", encoding="utf8")
        with patch.dict("os.environ", {"DATAPILOT_MAX_ROWS": "4"}, clear=True):
            client, cfg = online_settings(root, request_timeout=3)
            self.assertEqual(cfg.request_timeout, 3)
            self.assertEqual(online_settings(root)[1].request_timeout, 6)
            with self.assertRaises(ValueError):
                online_settings(root, prompt_version="other-template")
        self.assertEqual(client.model, "sql-local")
        clock = FakeClock()
        chats = Conversations(client, self.path, config=cfg, clock=clock)
        from datapilot_agent.llm.contracts import GenerateSQLResponse

        def generate(request, *, timeout):
            self.assertEqual(timeout, 3)
            return GenerateSQLResponse(request.request_id, client.model, "SELECT 1", source="local")

        with patch.object(client, "generate", generate):
            result = chats.ask("", "订单数")
        self.assertEqual(result["reason"], "SUCCESS")
        session, _ = chats.sessions[result["session"]]
        self.assertEqual((session.resource.max_rows, session.resource.timeout_seconds), (4, 1))
        self.assertEqual(session.policy.strategy, "I")
        self.assertEqual(session.tracer.spans[-1]["deadline"], 103)

    def test_drift_blocks_delegation(self):
        session = self.session("SELECT 1")

        def respond(timeout):
            main.model = "changed"
            return {}, [("tool", "订单数")]

        main = Main(respond)
        result = MainAgent(main, session).receive(("查订单数", lambda *_: None))
        self.assertEqual(result["calls"], 0)
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "MODEL_MISMATCH")

    def test_replan_timeout_stops_before_next_query(self):
        clock = FakeClock()
        plan = {"start": "2025-03", "end": "2025-04", "steps": ["orders"]}
        session = ChatSession(ScriptedClient("SELECT 0"), self.db, request_timeout=5, clock=clock)

        def respond(timeout):
            if not session.client.requests:
                self.assertEqual(timeout, 4)
                clock.advance(3)
                return {}, [("plan", plan)]
            self.assertEqual(timeout, 2)
            clock.advance(2)
            return {"content": "RANGE"}, []

        agent = MainAgent(Main(respond), session, llm_timeout=4)
        result = agent.receive(("月度分析", lambda *_: None))
        self.assertEqual((result["main_calls"], result["calls"]), (2, 1))
        self.assertEqual(session.tracer.spans[-1]["stop_reason"], "TIMEOUT")
        generation = next(s for s in session.tracer.spans if s["stage"] == "llm.generate")
        self.assertEqual(generation["llm_timeout"], 4)

    def test_expired_web_queue_never_dispatches(self):
        client = ScriptedClient()
        client.provider = "local"
        chats = Conversations(client, self.path, request_timeout=.001)
        with chats.lock:
            self.assertEqual(chats.ask("", "订单数")["reason"], "TIMEOUT")
        self.assertEqual(len(chats.sessions), 0)
        self.assertEqual(client.requests, [])

    def test_web_probe_repair_and_failure(self):
        from datapilot_agent.core.config import load_config
        from tests.test_verification import BAD, GOOD, QUESTION

        client = ScriptedClient(BAD, GOOD, BAD)
        client.provider = "local"
        cfg = load_config(env={}, provider="local", model_version=client.model, strategy="I")
        chats = Conversations(client, self.path, config=cfg)
        repaired = chats.ask("", QUESTION)
        self.assertEqual(repaired["table"]["rows"], [["13500"]])
        self.assertEqual(repaired["calls"], 2)
        with patch("datapilot_agent.verification.probe.Snapshot.execute", side_effect=ValueError):
            failed = chats.ask("", QUESTION)
        self.assertIn("未完成复查", failed["reply"])
        self.assertIsNotNone(failed["table"])
