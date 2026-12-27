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


class _InstanceIdentity:
    """持有实例引用，避免值相等误判或对象地址重用。"""

    def __init__(self, value):
        self.value = value

    def __hash__(self):
        return id(self.value)

    def __eq__(self, other):
        return type(other) is _InstanceIdentity and self.value is other.value


class ExecutionMemory:
    def __init__(self, results=None):
        self.results = {} if results is None else results
        self._running = set()
        self._failures = {}
        self.candidates = {}

    @property
    def store_identity(self):
        """返回当前结果字典的实例标识，供根作用域合并同一外部缓存的包装。"""
        return id(self.results)

    def lookup(self, key):
        """按查询键返回缓存的动作结果，未命中时返回 None。"""
        return self.results.get(key)

    def store(self, key, result):
        """保存已完成的动作结果，成功和有业务状态的失败均可复用。"""
        self.results[key] = result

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
        identity = getattr(resource, "cache_identity", None)
        if identity is None:
            identity = _InstanceIdentity(resource)
        else:
            # 显式可哈希标识沿用值共享，不可哈希标识按同一对象共享。
            try:
                hash(identity)
            except TypeError:
                identity = _InstanceIdentity(identity)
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

    @contextmanager
    def run_candidate(self, key, context, payload):
        """持有查询键期间更新候选状态，重入拒绝不改写已有候选。"""
        with self.running(key):
            self.record(context, payload, "running", cache_key=key)
            try:
                yield
            except Exception as exc:
                code = "TIMEOUT" if isinstance(exc, TimeoutError) else "SQL_ERROR"
                self.record(context, payload, "failed", error_code=code, cache_key=key)
                raise

    def release(self, context, *, standalone=False):
        """根请求释放自己的结果和修复记录，其他会话及根请求保持不变。"""
        if context.parent_request_id is not None and not standalone:
            return
        scope = (context.conv_id, context.root_request_id)
        for records in (self.results, self._failures, self.candidates):
            for key in list(records):
                if key[:2] == scope:
                    del records[key]
