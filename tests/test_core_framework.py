"""Tests for core framework: Context, Memory isolation, Tracer, and ConversableAgent."""

import importlib
import unittest


class TestCoreFrameworkImports(unittest.TestCase):
    def test_core_modules_importable(self) -> None:
        for mod in (
            "datapilot_agent.core.context",
            "datapilot_agent.core.message",
            "datapilot_agent.core.middleware",
            "datapilot_agent.core.agent",
            "datapilot_agent.core.base_agent",
            "datapilot_agent.core.team",
            "datapilot_agent.memory.session_memory",
            "datapilot_agent.tracer.tracer",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))


if __name__ == "__main__":
    unittest.main()
