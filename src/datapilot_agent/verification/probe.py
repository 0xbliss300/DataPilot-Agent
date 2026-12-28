"""单月净销售额与语义核验的合成反例。只接受演示库已知口径。"""
from datetime import date, timedelta
import re
from contextlib import nullcontext

from ..core.middleware import stage_budget

from ..resource.schema import SchemaResource
from ..resource.probe import Snapshot
from ..resource.stats import PROBE_DB, operation


def applicable_month(request, result):
    """返回月初日期。字段、规则、金额单位或标量形状不明确时跳过。"""
    return applicability(request, result)[0]


def applicability(request, result):
    """返回月初和不适用原因，不把原始问题、结果值写入原因。"""
    if (request.dialect != "sqlite" or set(request.schema) != set(SchemaResource.tables())
            or request.rules not in (SchemaResource().prompt_rules("schema-v2"), list(SchemaResource.rules), ["按下单月", "订单均已支付", "减去所有成功退款", "单位为分"])):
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


def check(sql, start, state, *, span=None, context=None, clock=None, resource=None, spec=None, analysis=None):
    """执行两个快照，返回反例代码。合成金额均为分，不使用业务结果作答案。"""
    if resource is None:
        return "not_applicable"
    with span("probe.build", agent="VerifierAgent") if span else nullcontext():
        if spec:
            from .semantic_probe import snapshots as make_snapshots, expected_rows
            from .semantic_validator import mismatch_code
            snapshots = [resource.snapshot(orders, refunds) for orders, refunds in make_snapshots(spec)]
        else:
            end = (start + timedelta(days=32)).replace(day=1)
            orders = [(1, start.isoformat(), 10000)]
            # 拆分不改变退款总额，同额无退款订单增加整笔实付，下月首日不贡献净额。
            # 无退款合计避开 10000，防止内连接丢单与重复累计相互抵消。
            last = (end - timedelta(days=1)).isoformat()
            extra = [(2, last, 6000), (3, last, 6000), (4, end.isoformat(), 7000)]
            snapshots = (resource.snapshot(orders, [(1, 1500)]),
                         resource.snapshot(orders + extra, [(1, 1000), (1, 500)]))
    values = []
    for index, db in enumerate(snapshots, 1):
        if context is not None:
            db.max_rows = min(context.max_rows, db.max_rows)
        cm = stage_budget(context, min(context.sql_timeout, db.timeout_seconds), clock) if context is not None else nullcontext()
        trace = span("probe.execute", agent="VerifierAgent", snapshot_index=index,
                     snapshot="A" if index == 1 else "B", executed=False) if span else nullcontext({})
        with trace as event, cm as timeout, operation(state, PROBE_DB, event):
            event.update(stage_timeout=timeout,
                         stage_timeout_ms=None if timeout is None else round(timeout * 1000, 3),
                         executed=True)
            state.probe_calls += 1
            result = (db.execute(sql) if timeout is None else db.execute(sql, timeout_seconds=timeout, max_rows=db.max_rows))
            rows = result.rows
        if spec:
            values.append(mismatch_code(spec, analysis, result, expected_rows(spec, db.orders, db.refunds)))
            continue
        if len(rows) != 1 or (rows[0][0] is not None and type(rows[0][0]) is not int):
            return "not_applicable"
        values.append(rows[0][0])
    if spec:
        return next((code for code in values if code), "pass")
    if values == [8500, 20500]:
        return "pass"
    if values == [8500, 30500]:
        return "DUPLICATED_ORDER_AMOUNT"
    return "NET_SALES_MISMATCH"
