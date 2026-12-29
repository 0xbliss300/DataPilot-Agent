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
    return _decimal(n*100,d)+"%" if d and n is not None else NA


def _trend(state, rows):
    values = {row[0]:row[1:] for row in rows}
    keys = ("实付（元）","退款（元）","净额（元）","订单数（笔）")
    labels = ["月份"]
    for key in keys:
        labels += [key,key+"变化额",key+"环比"]
    result, raw = [], []
    day = state.target.start
    while day<state.target.end:
        month = day.isoformat()[:7]
        current = values.get(month)
        previous = values.get(shift(day,-1).isoformat()[:7])
        line = [month]
        points = []
        for i in range(4):
            fmt = _decimal if i<3 else str
            value = current[i] if current else None
            base = previous[i] if previous else None
            delta = value - base if value is not None and base is not None else None
            points.extend((value, delta, (delta, base)))
            line.append(fmt(value) if value is not None else "缺数据")
            line.extend([fmt(delta), _rate(delta, base)] if delta is not None else ["缺数据", "缺数据"])
        if state.comparison == "overview":
            # 退款增加抵减净额，贡献与退款本身的增减方向相反。
            refund = -points[4] if points[4] is not None else None
            points.append(refund)
            line.append(_decimal(refund) if refund is not None else "缺数据")
        result.append(tuple(line))
        raw.append(tuple(points))
        day = shift(day,1)
    if state.comparison == "overview":
        labels.append("退款变化对净额贡献（元）")
    return labels, result, raw


def present(state, data):
    """返回可直接用于网页与命令行的表格和统计范围说明。"""
    table, note, _ = present_analysis(state, data)
    return table, note


def present_analysis(state, data):
    """同时返回逐行对齐的指标原值。金额以分计，派生比率保留分子和分母。"""
    g,m = state.commerce_group,state.metric
    meta = COMMERCE_METRICS[m]
    period = state.target
    note = f"统计期 {period.start} 至 {period.end-timedelta(days=1)}，按下单日归属。"
    scope = [LABELS[g], meta.aliases[0]]
    if state.category_id:
        scope.append(f"品类 {state.category_name}（编号 {state.category_id}）")
    if state.region:
        scope.append(state.region)
    if state.product_ids:
        scope.append("固定商品编号 " + "、".join(map(str,state.product_ids)))
    note += "范围 " + " · ".join(scope) + ("。" if state.category_id or state.region else " · 全店。")
    if state.baseline and g in ("category","product"):
        return comparison(state, data, note)
    keys = dict(product=["商品编号","商品"],category=["品类编号","品类"],
                category_month=["月份","品类编号","品类"],region=["地区"],user=[],trend=[])
    labels = keys[g]
    width = len(labels)
    rows = list(data.rows)
    if g=="trend":
        labels,rows,raw = _trend(state,rows)
        note += "环比基期为前一自然月。"
    else:
        total = None
        if m == "share" and all(row[-1] is not None for row in rows):
            total = sum(row[-1] for row in rows)
        ratio = m in ("order_rate","amount_rate","repeat_rate")
        def score(row):
            if ratio:
                return Fraction(row[-2],row[-1]) if row[-1] and row[-2] is not None else None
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
            direction = 1 if state.ordering=="asc" else -1
            rows.sort(key=lambda r:(score(r) is None,direction*(score(r) or 0),r[0]))
            labels.append("名次")
            note += f"按{meta.aliases[0]}{'升序' if direction==1 else '降序'}，同值并列，按{LABELS[g]}编号升序展示。"
            if state.top:
                rows = rows[:state.top]
                note += f"最多显示 {state.top} 项。"
        output, raw = [], []
        last,rank = None,0
        for index,row in enumerate(rows,1):
            line = list(row[:width])
            # 先排序和截取，再记录图表行。占比的分母始终覆盖截取前的所有分组。
            points = row[width:]
            if m == "share":
                points = (row[-1], total, (row[-1], total))
            elif ratio or m in ("avg", "combined"):
                points = (*points, tuple(row[-2:]))
            raw.append(tuple(points))
            if m=="share":
                line += [_decimal(row[-1]),_decimal(total),_rate(row[-1],total)]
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
    return QueryResult(tuple(labels),tuple(rows),data.elapsed_ms), note, tuple(raw)


def comparison(state, data, note):
    """基期与本期按实体编号对齐。缺月保留空值，只有可加总的净额贡献展示其余合计。"""
    label = LABELS[state.commerce_group]
    unit = COMMERCE_METRICS[state.metric].format
    rows = [(k,n,b,t,t-b if None not in (b,t) else None) for k,n,b,t in data.rows]
    if state.product_ids:
        positions = {k:i for i,k in enumerate(state.product_ids)}
        rows.sort(key=lambda r:positions[r[0]])
        note += "名单按本期选择，保持上轮展示顺序。"
    elif state.comparison=="change" and state.ordering=="asc":
        rows.sort(key=lambda r:(r[4] is None,r[4] or 0,r[0]))
        note += "按变化额升序。"
    else:
        direction = 1 if state.ordering=="asc" else -1
        rows.sort(key=lambda r:(r[3] is None,direction*(r[3] or 0),r[0]))
        note += "名单按本期选择。"
    if state.top and len(rows)>state.top:
        rest = rows[state.top:]
        rows = rows[:state.top]
        if state.comparison=="change" and state.metric in ("paid","net","refund","quantity") and all(r[4] is not None for r in rest):
            rows.append((None,"其余合计",*(sum(r[j] for r in rest) for j in (2,3,4))))
    output, raw = [], []
    for key,name,b,t,d in rows:
        vals = tuple(("缺数据" if x is None else _decimal(x) if unit=="元" else x) for x in (b,t,d))
        output.append((key,name,*vals,_rate(d,b) if b and b>0 else NA))
        raw.append((b,t,d,(d,b if b and b>0 else None)))
    note += f"基期 {state.baseline.month}，本期 {state.target.month}。"
    if state.top:
        note += f"前 {state.top} 项。"
    if any(r[4] is None for r in rows):
        note += "存在缺月，无法计算变化。"
    columns = (label+"编号",label,f"基期（{unit}）",f"本期（{unit}）",f"变化（{unit}）","变化率")
    return QueryResult(columns,tuple(output),data.elapsed_ms), note, tuple(raw)
