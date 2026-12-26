from dataclasses import FrozenInstanceError
import unittest

from datapilot_agent.memory.business_memory import BusinessMemory
from datapilot_agent.memory.types import BusinessState, PendingClarification
from datapilot_agent.memory.temporal import month_range


class BusinessMemoryTest(unittest.TestCase):
    def test_isolation_and_lifecycle(self):
        memory = BusinessMemory()
        state = BusinessState(metric="净销售额", target=month_range(2025, 3))
        pending = PendingClarification(BusinessState(metric="退款金额"), ("target",))
        memory.commit("a", state)
        for key in ("a", "b"):
            memory.save_pending(key, pending)
        self.assertIsNone(memory.get_confirmed("b"))
        self.assertEqual(memory.get_confirmed("a"), state)
        with self.assertRaises(FrozenInstanceError):
            state.metric = "退款金额"
        memory.cancel_pending("a")
        self.assertEqual(memory.get_confirmed("a"), state)
        memory.save_pending("a", pending)
        memory.commit("a", state)
        self.assertIsNone(memory.get_pending("a"))
        memory.clear("a")
        self.assertIsNone(memory.get_confirmed("a"))
        self.assertIs(memory.get_pending("b"), pending)
        memory.clear()
        self.assertIsNone(memory.get_pending("b"))
