"""动作规格复用与执行契约的回归测试。"""
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, Protocol, TypedDict
import unittest
from unittest.mock import Mock

from datapilot_agent.action import ActionExecutor, ActionOutput, ActionSpec, ClarifyInput, ClarifyResult, SQLInput
from datapilot_agent.action.clarify_action import clarify_spec
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.core.context import AgentContext
from datapilot_agent.core.middleware import AgentMiddleware, MiddlewarePipeline
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.resource.base import QueryDenied


class Echo:
    name = "echo"

    def run(self, context, payload):
        return ActionOutput.success(payload)


class ActionSpecTest(unittest.TestCase):
    def test_spec_is_immutable_and_shared_by_clarification_callers(self):
        spec = clarify_spec()
        self.assertIs(spec.input_type, ClarifyInput)
        self.assertIs(spec.output_type, ClarifyResult)
        self.assertIsNot(spec.action, clarify_spec().action)
        with self.assertRaises(FrozenInstanceError):
            spec.input_type = str
        executor = ActionExecutor(MiddlewarePipeline())
        executor.register_spec(spec)
        result = executor.execute(AgentContext("demo", "req", "mock"), spec.action,
                                  ClarifyInput("查询密码", False, None))
        self.assertEqual(result.status, "denied")

    def test_registration_rejects_invalid_payload_types(self):
        class PayloadProtocol(Protocol):
            name: str

        class PayloadDict(TypedDict):
            name: str

        executor = ActionExecutor(MiddlewarePipeline())
        for invalid in (Any, PayloadProtocol, PayloadDict, list[str]):
            for input_type, output_type in ((invalid, str), (str, invalid)):
                with self.subTest(input_type=input_type, output_type=output_type):
                    with self.assertRaises(TypeError):
                        executor.register(Echo(), input_type, output_type)
                    with self.assertRaises(TypeError):
                        executor.register_spec(ActionSpec(Echo(), input_type, output_type))

    def test_registration_requires_an_action_instance(self):
        executor = ActionExecutor(MiddlewarePipeline())
        with self.assertRaises(TypeError):
            executor.register_spec(ActionSpec(Echo, str, str))

    def test_renamed_action_cannot_be_registered_again(self):
        executor = ActionExecutor(MiddlewarePipeline())
        action = Echo()
        executor.register(action, str, str)
        action.name = "renamed"
        with self.assertRaises(ValueError):
            executor.register(action, str, str)
        self.assertEqual(executor.execute(None, action, "hello").status, "denied")

    def test_denial_result_comes_from_guard(self):
        seen = []

        class Guard(AgentMiddleware):
            def before_action(self, context, call):
                raise QueryDenied("guard message")

            def after_action(self, context, name, output):
                seen.append(output)

        def observe(exc):
            seen.append(str(exc))
            return ActionOutput.denied("observer message", error_code="OTHER")

        executor = ActionExecutor(MiddlewarePipeline([Guard()]))
        action = Echo()
        executor.register(action, str, str)
        result = executor.execute(None, action, "hello", on_denied=observe)
        self.assertEqual(result, ActionOutput.denied("guard message"))
        self.assertEqual(seen, ["guard message", result])

    def test_invalid_resource_result_never_reaches_cache_or_observer(self):
        execute = Mock(return_value=SimpleNamespace(rows=()))
        resource = SimpleNamespace(execute=execute, cache_identity="fake-resource")
        observer = Mock()
        cache = {}
        action = SQLAction(resource, AgentMemory(), observer=observer, turn_cache=cache)
        context = AgentContext("demo", "req", "mock")
        with self.assertRaises(TypeError):
            action.run(context, SQLInput("SELECT 1", "c"))
        self.assertEqual(cache, {})
        observer.assert_not_called()
        execute.assert_called_once()
