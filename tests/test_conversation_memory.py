"""完整轮次截断与独立的主模型历史视图。"""
import unittest

from datapilot_agent.memory import ConversationMemory


class ConversationTests(unittest.TestCase):
    def test_limit_isolation_and_clear(self):
        memory = ConversationMemory()
        for index in range(23):
            memory.append("a", str(index), "答", "SUCCESS")
        memory.append("b", "补充", "请给出年份", "CLARIFY")
        self.assertEqual(len(memory.history["a"]), 40)
        self.assertEqual(memory.history["a"][0].content, "3")
        self.assertEqual(memory.next_turn("a"), 24)
        view = memory.messages("a")
        self.assertEqual(len(view), 12)
        self.assertEqual(view[0], {"role": "user", "content": "17"})
        view.clear()
        self.assertEqual(len(memory.messages("a")), 12)
        memory.clear("a")
        self.assertEqual(memory.messages("a"), [])
        self.assertEqual(memory.next_turn("a"), 1)
        self.assertEqual(memory.messages("b")[-1]["content"], "请给出年份")

    def test_failed_calls_and_local_tables_are_private(self):
        memory = ConversationMemory()
        memory.append("a", "用户", "private-error", "TIMEOUT")
        self.assertFalse(memory.messages("a"))
        memory.append("a", "订单", "| 12345 |", "SUCCESS", local=True)
        self.assertNotIn("12345", str(memory.messages("a")))
        self.assertEqual(memory.history["a"][-1].content, "| 12345 |")
