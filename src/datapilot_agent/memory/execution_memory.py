"""同步执行记忆。候选按 SQL 原文区分，执行次数由 RunState 和资源统计维护。"""
from contextlib import contextmanager
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CandidateRecord:
    request_id: str
    candidate_id: str
    purpose: str
    status: str
    error_code: str
    cache_hit: bool
    cache_key: tuple | None = field(repr=False)


class ExecutionMemory:
    def __init__(self, results=None):
        self.results = {} if results is None else results
        self._running = set()
        self._failures = {}
        self.candidates = {}

    def record(self, context, payload, status, *, error_code="", cache_hit=False, cache_key=None):
        """按子请求、候选和用途区分执行记录，行数据只存一份。"""
        key = (context.conv_id, context.root_request_id, context.request_id,
               payload.candidate_id, payload.purpose)
        self.candidates[key] = CandidateRecord(
            context.request_id, payload.candidate_id, payload.purpose, status, error_code, cache_hit, cache_key
        )

    @staticmethod
    def key(context, resource, max_rows, sql):
        """同根的合法子请求可复用结果，授权、快照或资源限制变化时隔离。"""
        identity = getattr(resource, "cache_identity", resource)
        return (context.conv_id, context.root_request_id, context.snapshot_id,
                context.permission_version, identity, max_rows, sql.strip())

    def failures(self, context):
        """供 RunState 直接引用，独立子任务不共享重试终止条件。"""
        key = (context.conv_id, context.root_request_id, context.request_id)
        return self._failures.setdefault(key, set())

    @contextmanager
    def running(self, key):
        """同步请求防止同候选重入，异常退出不得遗留执行中标记。"""
        if key in self._running:
            raise RuntimeError("同一查询正在执行中")
        self._running.add(key)
        try:
            yield
        finally:
            self._running.discard(key)

    def release(self, context, *, standalone=False):
        """根请求释放自己的结果和修复记录，其他会话及根请求保持不变。"""
        if context.parent_request_id is not None and not standalone:
            return
        scope = (context.conv_id, context.root_request_id)
        for records in (self.results, self._failures, self.candidates):
            for key in list(records):
                if key[:2] == scope:
                    del records[key]
