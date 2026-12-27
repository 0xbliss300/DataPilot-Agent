"""执行缓存只在同一根请求和同一执行资源内复用。"""
from unittest import TestCase
from unittest.mock import Mock

from datapilot_agent.action.payloads import SQLInput
from datapilot_agent.action.sql_action import SQLAction
from datapilot_agent.core.context import AgentContext
from datapilot_agent.memory.execution_memory import ExecutionMemory
from datapilot_agent.memory.session_memory import AgentMemory
from datapilot_agent.resource.types import QueryResult


class EqualResource:
    def __init__(self, row):
        self.row = row
        self.calls = 0

    def __eq__(self, other):
        return isinstance(other, EqualResource)

    def __hash__(self):
        return 1

    def execute(self, sql, **limits):
        self.calls += 1
        return QueryResult(("value",), ((self.row,),), 0)


class UnhashableResource(EqualResource):
    __hash__ = None


class MemoryCacheBoundaryTest(TestCase):
    def setUp(self):
        self.memory = AgentMemory()
        self.root = AgentContext("conversation", "root", model_version="test")

    def query(self, resource, candidate="a"):
        action = SQLAction(resource, self.memory)
        return action.run(self.root.child("sql_analyst"), SQLInput("SELECT 1", candidate))

    def test_distinct_equal_resources_do_not_share_cached_rows(self):
        for resource_type in (EqualResource, UnhashableResource):
            with self.subTest(resource_type=resource_type):
                left, right = resource_type(1), resource_type(2)
                self.assertEqual(left, right)
                self.assertEqual(self.query(left).data.rows, ((1,),))
                self.assertEqual(self.query(right).data.rows, ((2,),))
                self.assertEqual(self.query(left, "b").data.rows, ((1,),))
                self.assertEqual((left.calls, right.calls), (1, 1))

    def test_explicit_resource_identity_shares_by_value_or_token_instance(self):
        left, right = UnhashableResource(1), UnhashableResource(2)
        for left_token, right_token, expected in (
            (("shared", 1), ("shared", 1), 1),
            (None, None, 2),
            ([], [], 2),
        ):
            with self.subTest(left_token=left_token):
                self.memory.release(self.root)
                left.cache_identity, right.cache_identity = left_token, right_token
                self.assertEqual(self.query(left).data.rows, ((1,),))
                self.assertEqual(self.query(right).data.rows, ((expected,),))
        right.cache_identity = left.cache_identity
        self.assertEqual(self.query(right).data.rows, ((1,),))

    def test_reentrant_candidate_does_not_overwrite_running_record(self):
        resource = EqualResource(1)
        action = SQLAction(resource, self.memory)
        payload = SQLInput("SELECT 1", "a")
        execute = resource.execute

        def reenter(*args, **kwargs):
            with self.assertRaisesRegex(RuntimeError, "执行中"):
                action.run(self.root, payload)
            record, = self.memory.execution.candidates.values()
            self.assertEqual(record.status, "running")
            return execute(*args, **kwargs)

        resource.execute = reenter
        self.assertEqual(action.run(self.root, payload).data.rows, ((1,),))

    def test_timeout_leaves_no_cached_result_or_running_marker(self):
        resource = EqualResource(1)
        action = SQLAction(resource, self.memory)
        payload = SQLInput("SELECT 1", "a")
        resource.execute = Mock(side_effect=(TimeoutError("driver timed out"), QueryResult(("value",), ((1,),), 0)))

        with self.assertRaises(TimeoutError):
            action.run(self.root, payload)
        self.assertFalse(self.memory.results)
        record, = self.memory.execution.candidates.values()
        self.assertEqual((record.status, record.error_code), ("failed", "TIMEOUT"))
        self.assertEqual(action.run(self.root, payload).data.rows, ((1,),))
        self.assertEqual(resource.execute.call_count, 2)

    def test_scope_attempts_all_releases_after_extra_cache_failure(self):
        failed = ExecutionMemory()
        other_scope = ("conversation", "other")
        healthy = ExecutionMemory({other_scope: object()})
        failure = RuntimeError("cache cleanup failed")
        failed.release = Mock(side_effect=failure)
        payload = SQLInput("SELECT 1", "a")

        with self.assertRaises(RuntimeError) as raised:
            with self.memory.execution_scope(self.root):
                self.assertIs(self.memory.scoped_execution(self.root, failed), failed)
                self.assertIs(self.memory.scoped_execution(self.root, healthy), healthy)
                self.query(EqualResource(1))
                healthy.record(self.root, payload, "running")
                healthy.failures(self.root).add(("SELECT 1", "SQL_ERROR"))
                healthy.results[(self.root.conv_id, self.root.root_request_id)] = object()

        self.assertIs(raised.exception, failure)
        self.assertFalse(self.memory.results)
        self.assertEqual(set(healthy.results), {other_scope})
        self.assertFalse(healthy.candidates)
        self.assertFalse(healthy.failures(self.root))
        self.assertIsNone(self.memory.scoped_execution(self.root, healthy))
