"""Read-only SQLite demo resource."""
from contextlib import closing
from pathlib import Path
import sqlite3
import re
from time import monotonic
from ..action.base import ActionOutput
from .base import QueryError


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
    def __init__(self, path):
        self.uri = Path(path).resolve().as_uri() + "?mode=ro"
        self.executions = 0

    def execute(self, sql):
        if len(sql) > 12000 or not re.match(r"\s*(select|with)\b", sql, re.I):
            raise ValueError("仅支持单条只读查询")
        with closing(sqlite3.connect(self.uri, uri=True, timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 50)
            db.set_authorizer(authorize)
            deadline = monotonic() + 2
            db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
            try:
                result = db.execute(sql)
                self.executions += 1
                rows = result.fetchmany(101)
            except sqlite3.Error as exc:
                if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_ERROR and "authorized" not in str(exc):
                    raise QueryError(str(exc)) from None
                raise ValueError("SQL 被拒绝、超时或超出资源限制") from None
            if len(rows) > 100:
                raise ValueError("结果超过 100 行，请缩小查询范围")
            return ActionOutput(tuple(c[0] for c in result.description), tuple(rows))
