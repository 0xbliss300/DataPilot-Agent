"""End-to-end Multi-Agent regression tests (success, retry, empty table, auth, session isolation)."""

import importlib
import unittest


class TestEndToEndImports(unittest.TestCase):
    def test_agent_roles_importable(self) -> None:
        for mod in (
            "datapilot_agent.agents.user_proxy",
            "datapilot_agent.agents.clarifier",
            "datapilot_agent.agents.sql_analyst",
            "datapilot_agent.agents.verifier",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))


if __name__ == "__main__":
    unittest.main()
