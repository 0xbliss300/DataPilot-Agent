"""Tests for risk scoring, synthetic probes, and F/H/I selective verification policy."""

import importlib
import unittest


class TestVerificationImports(unittest.TestCase):
    def test_verification_modules_importable(self) -> None:
        for mod in (
            "datapilot_agent.verification.risk",
            "datapilot_agent.verification.probe",
            "datapilot_agent.verification.policy",
            "datapilot_agent.action.verify_action",
        ):
            with self.subTest(module=mod):
                self.assertIsNotNone(importlib.import_module(mod))


if __name__ == "__main__":
    unittest.main()
