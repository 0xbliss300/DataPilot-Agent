from tests.test_team import SessionCase
from datapilot_agent.llm.mock_client import QUERY_B


class SessionTest(SessionCase):
    def test_followup_and_isolation(self):
        april = QUERY_B.replace("04-01", "05-01").replace("03-01", "04-01")
        s = self.session(QUERY_B, april)
        self.assertIn("13500", s.ask("2025 年 3 月净销售额是多少？"))
        self.assertIn("7000", s.ask("那4月呢？"))
        a, b = s.client.requests
        self.assertNotEqual(a.request_id, b.request_id)
        self.assertIn("2025年4月", b.question)
        self.assertIn("净销售额", b.question)
        self.assertNotIn("13500", b.question)
        self.assertEqual(len(s.memory.history[s.conv_id]), 4)
        self.assertFalse(s.memory.results)
        other = self.session()
        self.assertIn("年份", other.ask("那4月呢？"))
        self.assertFalse(other.client.requests)
        old = s.conv_id
        s.reset()
        self.assertNotEqual(old, s.conv_id)
        self.assertIn("指标", s.ask("4月呢"))
        self.assertEqual(self.db.executions, 2)

    def test_change_topic(self):
        s = self.session("SELECT 1", "SELECT 2")
        s.ask("2025年3月订单数")
        s.ask("全部订单总金额")
        self.assertIn("年份", s.ask("那4月呢？"))
        self.assertEqual(len(s.client.requests), 2)

    def test_cli_reset(self):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
        from pathlib import Path
        import runpy
        import sys
        from unittest.mock import patch
        from datapilot_agent.llm.chat import ChatClient
        from tests.test_team import ScriptedClient

        scripts = Path(__file__).resolve().parents[1] / "scripts"
        client = ScriptedClient(QUERY_B, QUERY_B.replace("04-01", "05-01").replace("03-01", "04-01"))
        output, settings = StringIO(), StringIO()
        db = self.path.parent / "data" / "demo.db"
        inputs = ["2025年3月净销售额", "那4月呢？", "/reset", "那4月呢？", "exit"]
        with (patch.object(sys, "path", [str(scripts), *sys.path]),
              patch.object(sys, "argv", ["chat.py"]),
              patch.object(ChatClient, "from_env", return_value=client),
              patch("init_demo_db.DB", db), patch("builtins.input", side_effect=inputs),
              redirect_stdout(output), redirect_stderr(settings),
              self.assertRaises(SystemExit) as stop):
            runpy.run_path(str(scripts / "chat.py"), run_name="__main__")
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("max_attempts=2", settings.getvalue())
        self.assertIn("年份", output.getvalue())
        self.assertEqual(len(client.requests), 2)
        self.assertIn("2025年4月", client.requests[1].question)
        trace = (self.path.parent / "reports/chat-trace.jsonl").read_text(encoding="utf8")
        self.assertEqual(trace.count('"stage": "request"'), 3)
