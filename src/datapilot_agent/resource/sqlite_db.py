"""Read-only SQLite demo resource."""
from contextlib import closing
from pathlib import Path
import sqlite3
import math
import re
from time import monotonic
from functools import partial
from .types import QueryResult, ResourceInfo, ResourceType
from .policy import FUNCTIONS, ResourcePolicy
from .stats import driver_call
from .errors import ResourceLimitExceeded
from .base import QueryDenied, QueryError, QueryTimeout
from .schema import SchemaResource


def extend_demo(path):
    """向已初始化的演示库追加合成订单。遇到已有业务月份或编号冲突时不覆盖。"""
    from calendar import monthrange
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for i in range(16):
            year, month = divmod(2023 * 12 + 10 + i, 12)
            month += 1
            prefix = f"{year:04d}-{month:02d}"
            if db.execute("SELECT 1 FROM orders WHERE day LIKE ?", (prefix + "-%",)).fetchone():
                continue
            count = 6 + (i * 3) % 7
            for j in range(count):
                day = 1 + j * (monthrange(year, month)[1] - 1) // (count - 1)
                oid = 10000 + 100 * i + j
                paid = 4500 + (i * 137 + j * 731) % 12000
                db.execute("INSERT INTO orders VALUES (?,?,?)", (oid, f"{prefix}-{day:02d}", paid))
                # 每月首单分两次退款，部分订单单次退款，其他订单无退款。
                refunds = [500, 300 + 50 * i] if not j else ([paid // 4] if j % 4 == 0 else [])
                db.executemany("INSERT INTO refunds VALUES (?,?)", [(oid, v) for v in refunds])


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb"):
        pass
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE orders(id INTEGER PRIMARY KEY, day TEXT, paid_cents INTEGER);
        CREATE TABLE refunds(order_id INTEGER, cents INTEGER);
        INSERT INTO orders VALUES (1,'2025-03-01',10000),(2,'2025-03-10',5000),(3,'2025-04-01',7000);
        INSERT INTO refunds VALUES (1,1000),(1,500);
        """)


COLUMNS = SchemaResource.columns


def authorize(op, table, column, database, trigger, *, policy=ResourcePolicy()):
    if op == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_READ and (database in ("main", None) and table in policy.allowed_tables
                                     and (not column or column in policy.allowed_columns[table])):
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_FUNCTION and column.lower() in policy.allowed_functions:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class SQLiteResource:
    info = ResourceInfo("business_db", ResourceType.SQL, "只读销售库")
    timeout_seconds = 2
    max_rows = 100

    def __init__(self, path, *, timeout_seconds=2, max_rows=100, policy=None):
        """仅允许调用方收紧演示库的时间和行数上限。"""
        caps = ResourcePolicy(timeout_seconds=timeout_seconds, max_rows=max_rows,
                              allowed_tools={"month_offset"} if policy is None else policy.allowed_tools)
        self._policy = caps if policy is None else policy.restrict(caps)
        self.schema = SchemaResource(self.policy.allowed_columns)
        self.timeout_seconds = self.policy.timeout_seconds
        self.max_rows = self.policy.max_rows
        self.cache_identity = object()
        self.uri = Path(path).resolve().as_uri() + "?mode=ro"
        self.executions = 0

    @property
    def policy(self):
        return self._policy

    def _connect(self, timeout=None):
        limit = self.timeout_seconds if timeout is None else timeout
        return sqlite3.connect(self.uri, uri=True, timeout=limit)

    def execute(self, sql, *, timeout_seconds=None, max_rows=None):
        """执行一条只读查询，耗时单位为毫秒。权限拒绝和超限不重试。"""
        cap = min(self.policy.timeout_seconds, self.timeout_seconds)
        limit = cap if timeout_seconds is None else min(cap, timeout_seconds)
        if limit <= 0 or (timeout_seconds is not None and not math.isfinite(timeout_seconds)):
            raise TimeoutError("请求总时间预算已耗尽")
        if max_rows is not None and (type(max_rows) is not int or max_rows < 1):
            raise ValueError("行数限制须为正整数")
        row_limit = min(self.policy.max_rows, self.max_rows, max_rows or self.max_rows)
        started = monotonic()
        if len(sql) > 12000 or not re.match(r"\s*(select|with)\b", sql, re.I):
            raise QueryDenied("仅支持单条只读查询")
        with closing(self._connect(limit)) as db:
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 50)
            db.set_authorizer(partial(authorize, policy=self.policy))
            deadline = started + limit
            db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
            try:
                driver_call()
                result = db.execute(sql)
                self.executions += 1
                rows = result.fetchmany(row_limit + 1)
            except sqlite3.Error as exc:
                if getattr(exc, "sqlite_errorcode", None) in (
                    sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED
                ):
                    raise QueryTimeout("SQL 执行超时") from None
                # 未知表也在授权清单之外。SQLite 可能在授权回调前就报表不存在。
                if (str(exc).startswith("no such table:") or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_AUTH
                        or "authorized" in str(exc) or isinstance(exc, sqlite3.ProgrammingError)):
                    raise QueryDenied("SQL 未获授权或包含多条语句") from None
                if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_ERROR:
                    raise QueryError(str(exc)) from None
                raise ValueError("SQL 被拒绝、超时或超出资源限制") from None
            # 短查询可能没有触发进度回调，仍要检查锁等待和取数耗时。
            finished = monotonic()
            if finished >= deadline:
                raise QueryTimeout("SQL 执行超时")
            if len(rows) > row_limit:
                raise ResourceLimitExceeded(f"结果超过 {row_limit} 行，请缩小查询范围")
            return QueryResult(tuple(c[0] for c in result.description), tuple(rows), (finished - started) * 1000)
