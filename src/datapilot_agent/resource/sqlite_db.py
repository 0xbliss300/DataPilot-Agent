"""Read-only SQLite demo resource."""
from contextlib import closing
from pathlib import Path
import sqlite3
import re
from time import monotonic
from ..action.base import QueryResult
from .base import QueryDenied, QueryError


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


COLUMNS = {"orders": {"id", "day", "paid_cents"}, "refunds": {"order_id", "cents"}}
FUNCTIONS = set("sum count avg min max total coalesce ifnull nullif round abs substr substring "
                "strftime date datetime julianday lower upper length trim row_number rank dense_rank lag lead".split())


def authorize(op, table, column, database, trigger):
    if op == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_READ and table in COLUMNS and (not column or column in COLUMNS[table]):
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_FUNCTION and column.lower() in FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class SQLiteResource:
    timeout_seconds = 2
    max_rows = 100

    def __init__(self, path):
        self.uri = Path(path).resolve().as_uri() + "?mode=ro"
        self.executions = 0

    def execute(self, sql):
        """执行一条只读查询，耗时单位为毫秒。权限拒绝和超限不重试。"""
        started = monotonic()
        if len(sql) > 12000 or not re.match(r"\s*(select|with)\b", sql, re.I):
            raise QueryDenied("仅支持单条只读查询")
        with closing(sqlite3.connect(self.uri, uri=True, timeout=self.timeout_seconds)) as db:
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 50)
            db.set_authorizer(authorize)
            deadline = started + self.timeout_seconds
            db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
            try:
                result = db.execute(sql)
                self.executions += 1
                rows = result.fetchmany(self.max_rows + 1)
            except sqlite3.Error as exc:
                # 未知表也在授权清单之外。SQLite 可能在授权回调前就报表不存在。
                if (str(exc).startswith("no such table:") or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_AUTH
                        or "authorized" in str(exc) or isinstance(exc, sqlite3.ProgrammingError)):
                    raise QueryDenied("SQL 未获授权或包含多条语句") from None
                if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_ERROR:
                    raise QueryError(str(exc)) from None
                raise ValueError("SQL 被拒绝、超时或超出资源限制") from None
            if len(rows) > self.max_rows:
                raise ValueError(f"结果超过 {self.max_rows} 行，请缩小查询范围")
            return QueryResult(tuple(c[0] for c in result.description), tuple(rows), (monotonic() - started) * 1000)
