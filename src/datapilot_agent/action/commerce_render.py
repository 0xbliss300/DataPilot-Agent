"""核验通过后才计算排名、占比和环比。金额保留整数分到最后一步。"""
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction

from ..verification.commerce_spec import shift, LABELS
from ..verification.metrics import COMMERCE_METRICS
from ..resource.types import QueryResult

NA = "不可计算"


def _decimal(n, d=100):
    return str((Decimal(n)/d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if d and n is not None else NA


def _rate(n,d):
    return _decimal(n*100,d)+"%" if d else NA


def _trend(state, rows):
    values = {row[0]:row[1:] for row in rows}
    keys = ("实付（元）","退款（元）","净额（元）","订单数（笔）")
    labels = ["月份"]
    for key in keys:
        labels += [key,key+"变化额",key+"环比"]
    result = []
    day = state.target.start
    while day<state.target.end:
        month = day.isoformat()[:7]
        current = values.get(month)
        previous = values.get(shift(day,-1).isoformat()[:7])
        line = [month]
        for i in range(4):
            fmt = _decimal if i<3 else str
            line.append(fmt(current[i]) if current else "缺数据")
            if current and previous:
                delta = current[i]-previous[i]
                line.extend([fmt(delta),_rate(delta,previous[i])])
            else:
                line.extend(["缺数据","缺数据"])
        result.append(tuple(line))
        day = shift(day,1)
    return labels,result


def present(state, data):
    """返回可直接用于网页与命令行的表格和统计范围说明。"""
    g,m = state.commerce_group,state.metric
    meta = COMMERCE_METRICS[m]
    period = state.target
    note = f"统计期 {period.start} 至 {period.end-timedelta(days=1)}，按下单日归属。"
    keys = dict(product=["商品编号","商品"],category=["品类编号","品类"],
                category_month=["月份","品类编号","品类"],region=["地区"],user=[],trend=[])
    labels = keys[g]
    width = len(labels)
    rows = list(data.rows)
    if g=="trend":
        labels,rows = _trend(state,rows)
        note += "环比基期为前一自然月。"
    else:
        numerator = sum(row[-1] for row in rows) if m=="share" else 0
        ratio = m in ("order_rate","amount_rate","repeat_rate")
        def score(row):
            if ratio:
                return Fraction(row[-2],row[-1]) if row[-1] else None
            return row[-1]

        if m in ("repeat","repeat_rate"):
            note += "期内至少两单计为复购。"
        if m=="quantity":
            note += "销量为已支付件数，未扣减退货。"
        if m=="share":
            labels += ["净额（元）","整体净额（元）","净额占比"]
        elif ratio:
            labels += {"amount_rate":["退款（元）","实付（元）"],"order_rate":["退款订单数","订单数"],
                       "repeat_rate":["复购人数","购买人数"]}[m]+[meta.aliases[0]]
        elif m in ("avg","combined"):
            labels += (["购买人数"] if m=="combined" else [])+["实付（元）","订单数","客单价（元）"]
        elif m!="unsold":
            labels.append(f"{meta.aliases[0]}（{meta.format}）")
        ranked = g in ("product","category") and m!="unsold"
        if ranked:
            rows.sort(key=lambda r:(score(r) is None,-(score(r) or 0),r[0]))
            labels.append("名次")
            note += f"按{meta.aliases[0]}降序，同值并列，按{LABELS[g]}编号升序展示。"
            if state.top:
                rows = rows[:state.top]
                note += f"最多显示 {state.top} 项。"
        output = []
        last,rank = None,0
        for index,row in enumerate(rows,1):
            line = list(row[:width])
            if m=="share":
                line += [_decimal(row[-1]),_decimal(numerator),_rate(row[-1],numerator)]
            elif ratio:
                line += (list(map(_decimal,row[-2:])) if m=="amount_rate" else list(row[-2:]))
                line.append(_rate(*row[-2:]))
            elif m in ("avg","combined"):
                line += list(row[width:-2])+[_decimal(row[-2]),row[-1],_decimal(row[-2],100*row[-1])]
            elif m!="unsold":
                line.append(_decimal(row[-1]) if meta.format=="元" else row[-1])
            if ranked:
                value = score(row)
                if value!=last:
                    last,rank = value,index
                line.append(rank if value is not None else NA)
            output.append(tuple(line))
        rows = output
    return QueryResult(tuple(labels),tuple(rows),data.elapsed_ms),note
