"""业务快照写入边界回归。"""
import unittest

from datapilot_agent.action.clarify_action import ClarifyAction
from datapilot_agent.action.payloads import ClarifyInput
from datapilot_agent.core.context import AgentContext
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.memory.types import BusinessState, PendingClarification
from datapilot_agent.resource.schema import SchemaResource


class MemoryBusinessBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.memory = AgentMemory()
        self.root = AgentContext("conv", "root", "mock")
        self.state = BusinessState(metric="订单数")
        self.pending = PendingClarification(self.state, ("target",))
        self.question = "2025年3月实付金额大于1000分的订单数"

    def test_success_replaces_pending_and_the_previous_confirmation(self):
        self.memory.commit_business(self.root, self.state)
        self.memory.save_pending(self.root, self.pending)
        self.memory.commit_business(self.root, None, fallback_question=self.question)
        self.assertIsNone(self.memory.business.get_confirmed("conv"))
        self.assertIsNone(self.memory.business.get_pending("conv"))
        self.assertEqual(self.memory.topics["conv"].template, self.question)
        self.assertIsNone(self.memory.business.snapshot("other").topic)
        with self.assertRaises(TypeError):
            self.memory.topics["conv"] = None

        self.memory.commit_business(self.root, self.state, fallback_question=self.question)
        self.assertIs(self.memory.business.get_confirmed("conv"), self.state)
        self.assertNotIn("conv", self.memory.topics)

        self.memory.commit_business(self.root, None)
        self.assertIsNone(self.memory.business.get_confirmed("conv"))

    def test_child_writes_cannot_change_root_business_state(self):
        child = self.root.child("sql")
        self.memory.commit_business(self.root, None, fallback_question=self.question)
        self.memory.save_pending(self.root, self.pending)
        self.memory.commit_business(child, self.state)
        self.memory.save_pending(child, PendingClarification(self.state, ("year",)))
        self.memory.cancel_pending(child)
        self.assertIsNone(self.memory.business.get_confirmed("conv"))
        self.assertIs(self.memory.business.get_pending("conv"), self.pending)
        self.assertEqual(self.memory.topics["conv"].template, self.question)

        self.memory.cancel_pending(self.root)
        self.assertIsNone(self.memory.business.get_pending("conv"))
        self.assertEqual(self.memory.topics["conv"].template, self.question)

    def test_business_reader_exposes_only_reads(self):
        for name in ("commit", "save_pending", "cancel_pending", "clear"):
            self.assertFalse(hasattr(self.memory.business, name))

    def test_mismatched_permissions_cannot_replace_business_state(self):
        self.memory.commit_business(self.root, self.state)
        self.memory.save_pending(self.root, self.pending)
        other_state = BusinessState(metric="退款金额", permission_version="other")

        with self.assertRaises(ValueError):
            self.memory.commit_business(self.root, other_state)
        with self.assertRaises(ValueError):
            self.memory.save_pending(self.root, PendingClarification(other_state, ("target",)))

        self.assertIs(self.memory.business.get_confirmed("conv"), self.state)
        self.assertIs(self.memory.business.get_pending("conv"), self.pending)

    def test_template_inheritance_remains_permission_checked(self):
        context = AgentContext("conv", "restricted", "mock", permission_version="restricted")
        self.memory.commit_business(context, None, fallback_question=self.question)
        topic = self.memory.topics["conv"]
        action = ClarifyAction()
        allowed = action.run(context, ClarifyInput(
            "那4月呢", confirmed_topic=topic, permission_version=context.permission_version,
            allowed_columns=SchemaResource.columns,
        ))
        self.assertEqual(allowed.data.resolved_question, "2025年4月实付金额大于1000分的订单数")
        revoked = action.run(self.root, ClarifyInput("那4月呢", confirmed_topic=topic))
        self.assertEqual(revoked.status, "denied")
        restricted_columns = action.run(context, ClarifyInput(
            "那4月呢", confirmed_topic=topic, permission_version=context.permission_version,
            allowed_columns={"orders": ("id",)},
        ))
        self.assertEqual(restricted_columns.status, "denied")
