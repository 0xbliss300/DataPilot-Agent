"""受限双快照反例。独立按订单计算期望，合成值只留在本地。"""
from collections import defaultdict
from datetime import date, timedelta


def snapshots(spec):
    """第一份仅一笔订单，第二份拆分退款并添加同额订单、边界外订单。"""
    start = spec.period.start if spec.period else date(2025, 3, 1)
    end = spec.period.end if spec.period else date(2025, 5, 1)
    first = spec.order_id if spec.order_id is not None else 11
    orders = [(first, start.isoformat(), 10000)]
    # 指定编号时第一份故意不命中，检查空集合和零值的区别。
    yield ([] if spec.order_id is not None else orders), ([] if spec.order_id is not None else [(first, 1500)])
    last = (end - timedelta(days=1)).isoformat()
    extra = [(first+1, last, 6000), (first+2, last, 6000), (first+3, end.isoformat(), 7000)]
    if start > date.min:
        extra.append((first+4, (start - timedelta(days=1)).isoformat(), 1300))
    yield orders + extra, [(first, 1000), (first, 500)]


def expected_rows(spec, orders, refunds):
    """计算小型反例快照的行，计数单位为笔或次，金额为分。"""
    by_id = defaultdict(list)
    for oid, cents in refunds:
        by_id[oid].append(cents)
    totals = defaultdict(int)
    for oid, day, paid in orders:
        if spec.order_id is not None and oid != spec.order_id:
            continue
        if spec.period and not spec.period.start <= date.fromisoformat(day) < spec.period.end:
            continue
        values = by_id[oid]
        key = {"": None, "订单编号": oid, "日期": day, "月份": day[:7]}[spec.dimension]
        totals[key] += {"实付金额": paid, "净销售额": paid - sum(values), "退款金额": sum(values),
                        "订单数": 1, "退款次数": len(values), "退款订单数": int(bool(values))}[spec.metric]
    if not spec.dimension:
        return ((totals.get(None, 0 if spec.empty_policy == "ZERO" else None),),)
    return tuple(sorted(totals.items(), reverse=spec.sort == "DESC"))
