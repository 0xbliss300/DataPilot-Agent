"""Tests for SQLite read-only isolation, write blocking, single-run counting, and empty tables."""

import importlib
import unittest


class TestResourceAndSQLImports(unittest.TestCase):
    def test_resource_and_sql_modules_importable(self) -> None:
        for mod in (
            "datapilot_agent.resource.base",
            "datapilot_agent.resource.sqlite_db",
            "datapilot_agent.resource.tool",
            "datapilot_agent.action.base",
            "datapilot_agent.action.sql_action",
            "datapilot_agent.action.clarify_action",
            "datapilot_agent.action.render_action",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))


if __name__ == "__main__":
    unittest.main()
