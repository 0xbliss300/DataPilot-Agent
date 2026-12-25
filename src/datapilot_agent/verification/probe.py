"""单月净销售额的合成反例。只接受演示库已知口径。"""
from datetime import date, timedelta
import re
import sqlite3
from contextlib import nullcontext

from ..core.middleware import stage_budget

from ..resource.schema import SchemaResource
from ..resource.sqlite_db import SQLiteResource


def applicable_month(request, result):
    """返回月初日期。字段、规则、金额单位或标量形状不明确时跳过。"""
    return applicability(request, result)[0]


def applicability(request, result):
    """返回月初和不适用原因，不把原始问题、结果值写入原因。"""
    if (request.dialect != "sqlite" or set(request.schema) != set(SchemaResource.tables())
            or request.rules not in (list(SchemaResource.rules), ["按下单月", "订单均已支付", "减去所有成功退款", "单位为分"])):
        return None, "UNSUPPORTED_SCHEMA"
    if not result.rows:
        return None, "EMPTY_RESULT"
    if len(result.columns) != 1 or len(result.rows) != 1 or type(result.rows[0][0]) is not int:
        return None, "UNSUPPORTED_SHAPE"
    text = re.sub(r"\s+", "", request.question).rstrip("。?？")
    match = re.fullmatch(r"(?:请问|查询|统计)?(\d{4})[年-](0?[1-9]|1[0-2])月?的?净销售额"
                         r"(?:是多少|多少)?(?:[，,（(]?单位[为：:]?分[）)]?)?", text)
    if match and 1 <= int(match[1]) <= 9998:
        return date(int(match[1]), int(match[2]), 1), None
    return None, "UNSUPPORTED_METRIC"


class Snapshot(SQLiteResource):
    """复用生产查询限制，连接仅在一次候选执行期间存在。"""
    def __init__(self, orders, refunds, *, timeout_seconds=2):
        self.orders = orders
        self.refunds = refunds
        self.timeout_seconds = timeout_seconds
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


def check(sql, start, state, *, span=None, context=None, clock=None):
    """执行两个快照，返回反例代码。合成金额均为分，不使用业务结果作答案。"""
    with span("probe.build", agent="VerifierAgent") if span else nullcontext():
        end = (start + timedelta(days=32)).replace(day=1)
        orders = [(1, start.isoformat(), 10000)]
        # 拆分不改变退款总额，同额无退款订单增加整笔实付，下月首日不贡献净额。
        # 无退款合计避开 10000，防止内连接丢单与重复累计相互抵消。
        last = (end - timedelta(days=1)).isoformat()
        extra = [(2, last, 6000), (3, last, 6000), (4, end.isoformat(), 7000)]
        snapshots = (Snapshot(orders, [(1, 1500)]),
                     Snapshot(orders + extra, [(1, 1000), (1, 500)]))
    values = []
    for index, db in enumerate(snapshots, 1):
        if context is not None:
            db.max_rows = min(context.max_rows, db.max_rows)
        cm = stage_budget(context, context.sql_timeout, clock) if context is not None else nullcontext()
        trace = span("probe.execute", agent="VerifierAgent", snapshot_index=index,
                     snapshot="A" if index == 1 else "B", executed=False) if span else nullcontext({})
        with trace as event, cm as timeout:
            event.update(stage_timeout=timeout,
                         stage_timeout_ms=None if timeout is None else round(timeout * 1000, 3),
                         executed=True)
            state.probe_calls += 1
            rows = (db.execute(sql) if timeout is None else db.execute(sql, timeout_seconds=timeout)).rows
        if len(rows) != 1 or (rows[0][0] is not None and type(rows[0][0]) is not int):
            return "not_applicable"
        values.append(rows[0][0])
    if values == [8500, 20500]:
        return "pass"
    if values == [8500, 30500]:
        return "DUPLICATED_ORDER_AMOUNT"
    return "NET_SALES_MISMATCH"
