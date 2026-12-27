"""独立合成数据资源。只接收数据行，无法传入业务连接、路径或建表脚本。"""
import sqlite3
from .policy import ResourcePolicy
from .sqlite_db import SQLiteResource
from .types import ResourceInfo, ResourceType


class ProbeResource:
    info = ResourceInfo("probe_db", ResourceType.PROBE, "隔离的反例快照")

    def __init__(self, policy=None):
        self._policy = policy or ResourcePolicy()

    @property
    def policy(self):
        """合成快照沿用组装时确定的只读授权。"""
        return self._policy

    def snapshot(self, orders, refunds):
        """每个快照的每次执行都重新建库，关闭连接即释放数据。"""
        return Snapshot(orders, refunds, policy=self.policy)


class Snapshot(SQLiteResource):
    """复用生产查询限制，连接仅在一次候选执行期间存在。"""
    info = ProbeResource.info

    def __init__(self, orders, refunds, *, timeout_seconds=2, policy=None):
        self._policy = (policy or ResourcePolicy()).restrict(ResourcePolicy(timeout_seconds=timeout_seconds))
        self.orders = tuple(orders)
        self.refunds = tuple(refunds)
        self.timeout_seconds = self.policy.timeout_seconds
        self.max_rows = self.policy.max_rows
        self.executions = 0

    def _connect(self, timeout=None):
        db = sqlite3.connect(":memory:")
        try:
            db.executescript("""
                CREATE TABLE orders(id INTEGER PRIMARY KEY, day TEXT, paid_cents INTEGER);
                CREATE TABLE refunds(order_id INTEGER, cents INTEGER);
            """)
            db.executemany("INSERT INTO orders VALUES (?,?,?)", self.orders)
            db.executemany("INSERT INTO refunds VALUES (?,?)", self.refunds)
            return db
        except Exception:
            db.close()
            raise
