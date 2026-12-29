"""将同一张表的指标按单位拆分，保留来源行列供核对。"""
from datetime import timedelta

from ..verification.commerce_spec import LABELS, shift
from ..verification.metrics import COMMERCE_METRICS, METRICS
from .selector import kind
from .types import Chart, Series
from .validator import valid


def _chart(title, style, unit, labels, lines):
    storage = {"元": "cents", "%": "percent", "元/单": "average"}.get(unit, "integer")
    return Chart(title=title, kind=style, unit=unit, type=storage, labels=labels, series=lines)


def _charts(state, table, values):
    group, metric = state.commerce_group, state.metric
    width = dict(trend=1, category_month=3, user=0, region=1, product=2, category=2)[group]
    rows = table.rows
    indices = list(range(len(rows)))

    def series(name, offset, ids=indices):
        col = width + offset
        return Series(name=name, column=col, rows=ids,
                      raw=[values[i][offset] if i is not None else None for i in ids],
                      text=[str(rows[i][col]) if i is not None else "缺数据" for i in ids])

    if group == "category_month":
        # 逐品类对齐到完整日历轴，不能把缺失月份当成零。
        months, day = [], state.target.start
        while day < state.target.end:
            months.append(day.isoformat()[:7])
            day = shift(day, 1)
        groups = {}
        for i, (month, key, name, *_) in enumerate(rows):
            lookup = groups.setdefault((key, name), {})
            if month in lookup or month not in months:
                return
            lookup[month] = i
        lines = [series(name, 0, [lookup.get(m) for m in months])
                 for (_, name), lookup in groups.items()]
        yield _chart("品类净额", "line", "元", months, lines)
        return

    labels = [str(row[width-1]) if width else "全店" for row in rows]
    if group == "trend":
        if state.comparison=="overview":
            yield _chart("净额贡献", "bar", "元", [labels[-1]],
                         [series("实付变化贡献",1,[len(rows)-1]),series("退款变化贡献",12,[len(rows)-1])])
        names = ["实付", "退款", "净额", "订单数"]
        for title, style, unit, offset, fields in (
                ("金额趋势", "line", "元", 0, range(3)), ("订单趋势", "line", "笔", 0, [3]),
                ("金额变化", "bar", "元", 1, range(3)), ("订单变化", "bar", "笔", 1, [3]),
                ("环比", "bar", "%", 2, range(4))):
            yield _chart(title, style, unit, labels, [series(names[j], j*3+offset) for j in fields])
        return

    if group in ("product", "category"):
        if len({row[0] for row in rows}) != len(rows):
            return
        if len(set(labels)) < len(labels):
            labels = [f"{row[1]} · #{row[0]}" for row in rows]
    meta = COMMERCE_METRICS[metric]
    if state.baseline and group in ("category","product"):
        unit, name = meta.format, meta.aliases[0]
        yield _chart(name+"变化","horizontal",unit,labels,[series("变化额",2)])
        yield _chart("两期对比","bar",unit,labels,
                     [series(state.baseline.month,0),series(state.target.month,1)])
        yield _chart("变化率","horizontal","%",labels,[series("变化率",3)])
        return
    style = kind(state, values)
    if metric == "combined":
        yield _chart("购买人数", style, "人", labels, [series("购买人数", 0)])
    title = "客单价" if metric == "combined" else meta.aliases[0]
    unit = "元/单" if metric == "combined" else meta.format
    yield _chart(title, style, unit, labels, [series(title, len(values[0])-1)])


def _sales(result):
    """原两表和单品查询已直接返回整数，保留原表分或笔的单位。"""
    state, table = result.display_state, result.table
    if result.verified_product:
        title, dimension, start, end = "净销售额", "单品", "", ""
        formula = COMMERCE_METRICS["net"].formula
        labels, ids = ["单品"], [0]
    elif state and state.metric in METRICS and state.target and not state.commerce_group:
        title = state.metric
        formula = METRICS[title].hint
        first, last = state.target.start, state.target.end
        if state.baseline:
            first, last = min(first, state.baseline.start), max(last, state.baseline.end)
        start, end = first.isoformat(), (last - timedelta(days=1)).isoformat()
        if state.baseline or state.dimensions == ("月份",):
            dimension = "月份"
            lookup = {row[0]: i for i, row in enumerate(table.rows)}
            if len(lookup) != len(table.rows):
                return None
            labels, day = [], first.replace(day=1)
            while day < last and len(labels) <= 100:
                labels.append(day.isoformat()[:7])
                day = shift(day, 1)
            if len(labels) > 100 or not lookup.keys() <= set(labels):
                return None
            ids = [lookup.get(m) for m in labels]
        elif not state.dimensions:
            dimension, labels, ids = "全店", ["全店"], [0]
        else:
            return None
    else:
        return None
    col = int(dimension == "月份")
    if len(table.columns) != col + 1 or (not col and len(table.rows) != 1):
        return None
    points = [table.rows[i][col] if i is not None else None for i in ids]
    line = Series(name=title, column=col, rows=ids, raw=points,
                  text=["缺数据" if i is None else str(table.rows[i][col]) for i in ids])
    chart = _chart(title, "line" if col else "kpi", METRICS[title].unit, labels, [line])
    if valid(chart, table):
        return dict(dataset=result.dataset, dimension=dimension, start=start, end=end,
                    basis="下单日", formula=formula, charts=[chart])
    return None


def build(result):
    """仅将已核验的业务结果转成网页数据，无适用图形时返回空。"""
    if not result.verified or result.reason != "SUCCESS" or not result.table or not result.table.rows:
        return None
    try:
        if result.display_values:
            return _commerce(result.display_state, result.table, result.display_values)
        return _sales(result)
    except (IndexError, TypeError, KeyError, ValueError, OverflowError):
        # 图表是可选增强，无法验证其结构时不能影响正常的文本查询。
        return None


def _commerce(state, table, values):
    """仅使用经营查询已核验的原值。未知结构、空集或无有效点时保留原表。"""
    if not state or len(values) != len(table.rows) or state.metric == "unsold":
        return None
    if not values[0] or any(len(row) != len(values[0]) for row in values):
        return None
    meta = COMMERCE_METRICS[state.metric]
    if state.commerce_group not in meta.groups or not state.target:
        return None
    charts = [chart for chart in _charts(state, table, values) if valid(chart, table)]
    if charts:
        return dict(dataset=meta.version, metric=state.metric, dimension=LABELS[state.commerce_group],
                    start=(state.baseline or state.target).start.isoformat(),
                    end=(state.target.end-timedelta(days=1)).isoformat(),
                    basis=meta.time_basis, charts=charts,
                    formula=meta.formula + ("。退款变化贡献等于基期退款减本期退款" if state.comparison=="overview"
                                            else "。变化额为本期减基期，变化率以正基期为分母"
                                           if state.baseline and state.comparison!="overview" else ""),
                    components={
                        "share": ["净额（分）", "整体净额（分）"],
                        "amount_rate": ["退款（分）", "实付（分）"],
                        "order_rate": ["退款订单数", "订单数"],
                        "repeat_rate": ["复购人数", "购买人数"],
                        "avg": ["实付（分）", "订单数"],
                        "combined": ["实付（分）", "订单数"],
                    }.get(state.metric, []))
    return None
