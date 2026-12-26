"""动作注册、权限和中间件生命周期。"""
from dataclasses import dataclass
import unittest

from datapilot_agent.action import Action, ActionOutput, ActionExecutor
from datapilot_agent.action.payloads import SQLInput, ClarifyInput, VerifyInput
from datapilot_agent.core.middleware import AgentMiddleware, MiddlewarePipeline, PermissionGuardMiddleware
from datapilot_agent.resource.base import QueryDenied


@dataclass(frozen=True)
class AddInput:
    left: int
    right: int


class AddAction:
    name = "add"

    def run(self, context, payload: AddInput) -> ActionOutput[int]:
        return ActionOutput.success(payload.left + payload.right)


class ExecutorTest(unittest.TestCase):
    def test_add_and_registration(self):
        events = []

        class Recorder(AgentMiddleware):
            def before_action(self, context, call):
                events.append((call.name, call.stage, call.attempt, call.candidate_id))

            def after_action(self, context, name, output):
                events.append((name, output.data))

        executor = ActionExecutor(MiddlewarePipeline([
            PermissionGuardMiddleware(allowed_actions={"add"}), Recorder()]))
        action = AddAction()
        self.assertIsInstance(action, Action)
        payload = AddInput(2, 3)
        self.assertEqual(executor.execute(None, action, payload).status, "denied")
        executor.register(action, AddInput, int)
        with self.assertRaises(ValueError):
            executor.register(AddAction(), AddInput, int)
        self.assertEqual(executor.execute(None, AddAction(), payload).status, "denied")
        with self.assertRaises(TypeError):
            executor.execute(None, action, "2+3")
        output = executor.execute(None, action, payload, stage="calculate", attempt=1, candidate_id="c")
        self.assertEqual(output.data, 5)
        self.assertEqual(events, [("add", "calculate", 1, "c"), ("add", 5)])

    def test_output_type(self):
        class Broken(AddAction):
            def run(self, context, payload):
                return bad

        action = Broken()
        executor = ActionExecutor(MiddlewarePipeline())
        executor.register(action, AddInput, int)
        for bad in (1, ActionOutput.success("5"), ActionOutput.failure("ERROR", data="5")):
            with self.assertRaises(TypeError):
                executor.execute(None, action, AddInput(2, 3))

    def test_structured_precheck(self):
        guard = PermissionGuardMiddleware()
        for name, payload in (
            ("sql", SQLInput("DELETE FROM orders", "c")),
            ("verify", VerifyInput(None, "SELECT * FROM users_secret", None, "c", None)),
            ("clarify", ClarifyInput("查询密码", False, None)),
            ("sql", SQLInput(None, "c")),
            ("verify", VerifyInput(None, 1, None, "c", None)),
            ("sql", ClarifyInput("查询订单", False, None)),
            ("clarify", SQLInput("SELECT 1", "c")),
            ("render", SQLInput("DELETE FROM orders", "c")),
            ("monthly", VerifyInput(None, "SELECT * FROM users_secret", None, "c", None)),
        ):
            with self.subTest(name=name, payload=payload), self.assertRaises(QueryDenied):
                guard.before_action(None, name, payload)

    def test_denial_never_runs_action(self):
        events = []

        class Recorder(AgentMiddleware):
            def after_action(self, context, name, output):
                events.append(output.status)

        class Forbidden:
            name = "sql"

            def run(self, context, payload):
                raise AssertionError("拒绝后仍执行")

        executor = ActionExecutor(MiddlewarePipeline([PermissionGuardMiddleware(), Recorder()]))
        action = Forbidden()
        executor.register(action, SQLInput, int)
        output = executor.execute(None, action, SQLInput("DELETE FROM orders", "c"))
        self.assertEqual(output.status, "denied")
        self.assertEqual(events, ["denied"])
        output = executor.execute(None, action, SQLInput("DELETE FROM orders", "c"),
                                  on_denied=lambda exc: ActionOutput.success(123))
        self.assertEqual(output.status, "denied")
        self.assertIsNone(output.data)
        self.assertEqual(events, ["denied", "denied"])
