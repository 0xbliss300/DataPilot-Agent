"""只使用识别出的枚举、日期和授权表列生成同库参考查询。"""
from dataclasses import replace

from .commerce_spec import LABELS, REGIONS, shift
from .metrics import COMMERCE_METRICS


def bounds(state):
    start = state.target.start
    return (shift(start,-1) if state.commerce_group=="trend" and state.comparison!="overview" else start), state.target.end


def instruction(state):
    """原始列按维度升序输出。程序使用全组数据计算排名、占比和环比。"""
    group = state.commerce_group
    start,end = bounds(state)
    meta = COMMERCE_METRICS[state.metric]
    dims = dict(product="商品编号、商品名称",category="品类编号、品类名称",
                category_month="下单月份YYYY-MM、品类编号、品类名称",region="地区",
                trend="下单月份YYYY-MM",user="")
    cols = "、".join(filter(None,[dims[group],meta.fields]))
    paths = {
        "product": "从 order_items i 关联 products p (i.product_id=p.id) 和 orders o (i.order_id=o.id)。商品编号、名称用 p.id,p.name。",
        "category": "从 order_items i 关联 orders o (i.order_id=o.id)、products p (i.product_id=p.id)、categories c (p.category_id=c.id)。品类用 c.id,c.name。",
        "user": "只用 orders o，返回一行。",
        "region": "orders o 关联 users u (o.user_id=u.id)，按 u.region 分组。",
        "trend": "按 substr(o.day,1,7) 分组，orders o 左连接按 order_id 汇总的退款。",
    }
    path = paths["category" if group=="category_month" else group]
    if state.metric=="unsold":
        path = "以 products p 为主表，对期内订单明细用 NOT EXISTS。"
    if state.metric in ("net","share","refund","amount_rate","order_rate"):
        path += "退款按 item_id 汇总后以 i.id 左连接，明细金额用 i.paid_cents。"
    hints = dict(quantity="销量用 SUM(i.quantity)。",buyers="购买人数用 COUNT(DISTINCT o.user_id)。",
                 combined="分别计算 COUNT(DISTINCT o.user_id)、SUM(o.paid_cents)、COUNT(*)。",
                 avg="只计算 SUM(o.paid_cents) 和 COUNT(*)，不做除法。",
                 repeat="子查询按 user_id 分组，外层仅统计订单数至少为二的用户数。",
                 repeat_rate="内层按 user_id 汇总订单数 n，外层统计 n>=2 的人数和总人数。")
    if state.region:
        path += f"通过 orders.user_id 关联 users.id，限制地区 users.region='{state.region}'。"
    if state.category_id:
        path += f"限制 products.category_id={state.category_id}。"
    if state.product_ids:
        path += f"限制商品 products.id IN ({','.join(map(str,state.product_ids))})。"
    if state.baseline and group in ("category","product"):
        page = f"LIMIT {state.batch_size} OFFSET {state.batch_offset}。" if state.batch_size else ""
        entity_rule = "只保留本期实体" if state.comparison=="select_current" else "两期实体取并集"
        return (path + hints.get(state.metric,"") + f"按下单日分别汇总{meta.aliases[0]}，"
                f"基期[{state.baseline.start},{state.baseline.end})，本期[{start},{end})。"
                f"{meta.formula}。按{LABELS[group]}编号升序，输出编号、名称、基期值、本期值，"
                f"金额为整数分。{entity_rule}，单期未售记零，整月无订单保留NULL。"+page)
    return (path + hints.get(state.metric,"") + f"按下单日 day >= '{start}' AND day < '{end}'，统计{LABELS[group]}{meta.aliases[0]}。"
            f"{meta.formula}。只输出{cols}。按维度列升序，返回全部组，不计算派生比率、排名或截断。")


def reference(state):
    """返回原始整数分、计数和分组键。退款先按目标粒度归并。"""
    g,m = state.commerce_group,state.metric
    start,end = bounds(state)
    where = f"o.day >= '{start}' AND o.day < '{end}'"
    if state.region:
        if state.region not in REGIONS:
            raise ValueError("地区无效")
        where += f" AND o.user_id IN (SELECT id FROM users WHERE region='{state.region}')"
    if any(type(key) is not int or key < 1 for key in (*state.product_ids, state.category_id or 1)):
        raise ValueError("实体编号无效")
    if state.baseline and g in ("product","category"):
        return _comparison(state)
    if g=="trend":
        return f"""WITH r AS (SELECT order_id,SUM(cents) v FROM refunds GROUP BY order_id)
        SELECT substr(o.day,1,7),SUM(o.paid_cents),SUM(COALESCE(r.v,0)),
        SUM(o.paid_cents-COALESCE(r.v,0)),COUNT(o.id)
        FROM orders o LEFT JOIN r ON r.order_id=o.id WHERE {where} GROUP BY 1 ORDER BY 1"""
    if g in ("user","region"):
        if m in ("repeat","repeat_rate"):
            denominator = ",COUNT(*)" if m=="repeat_rate" else ""
            return f"""WITH u AS (SELECT user_id,COUNT(*) n FROM orders o WHERE {where} GROUP BY user_id)
                    SELECT COUNT(CASE WHEN n>=2 THEN 1 END){denominator} FROM u"""
        expr = dict(buyers="COUNT(DISTINCT user_id)",avg="SUM(o.paid_cents),COUNT(*)",
                    combined="COUNT(DISTINCT user_id),SUM(o.paid_cents),COUNT(*)")[m]
        if g=="region":
            return f"SELECT u.region,{expr} FROM orders o JOIN users u ON u.id=o.user_id WHERE {where} GROUP BY 1 ORDER BY 1"
        return f"SELECT {expr} FROM orders o WHERE {where}"
    filters = ""
    if state.category_id:
        filters += f" AND p.category_id={state.category_id}"
    if state.product_ids:
        filters += " AND p.id IN ("+",".join(map(str,state.product_ids))+")"
    if m=="unsold":
        return f"""SELECT p.id,p.name FROM products p WHERE 1=1 {filters} AND NOT EXISTS (
            SELECT 1 FROM order_items i JOIN orders o ON i.order_id=o.id
            WHERE i.product_id=p.id AND {where}) ORDER BY p.id"""
    dim = "p.id,p.name" if g=="product" else "c.id,c.name"
    join = "" if g=="product" else " JOIN categories c ON c.id=p.category_id"
    if g=="category_month":
        dim = "substr(o.day,1,7),"+dim
    key = "1,2,3" if g=="category_month" else "1,2"
    net = "SUM(i.paid_cents-COALESCE(r.v,0))"
    expr = dict(net=net,share=net,quantity="SUM(i.quantity)",paid="SUM(i.paid_cents)",
                refund="SUM(COALESCE(r.v,0))",amount_rate="SUM(COALESCE(r.v,0)),SUM(i.paid_cents)",
                order_rate="COUNT(DISTINCT CASE WHEN r.v>0 THEN o.id END),COUNT(DISTINCT o.id)",
                orders="COUNT(DISTINCT o.id)",buyers="COUNT(DISTINCT o.user_id)")[m]
    if "r.v" in expr:
        join += " LEFT JOIN (SELECT item_id,SUM(cents) v FROM refunds GROUP BY item_id) r ON r.item_id=i.id"
    return f"""SELECT {dim},{expr} FROM order_items i JOIN orders o ON i.order_id=o.id
        JOIN products p ON p.id=i.product_id {join} WHERE {where} {filters} GROUP BY {key} ORDER BY {key}"""


def _comparison(state):
    """两期分别按明细聚合再对齐，避免退款或跨月连接放大金额。"""
    def period(window):
        return reference(replace(state, target=window, baseline=None))
    def value(alias, window):
        # 只有全库该月有订单时，实体未售才可以视作零。
        return (f"CASE WHEN EXISTS (SELECT 1 FROM orders WHERE day>='{window.start}' AND day<'{window.end}') "
                f"THEN COALESCE({alias}.v,0) END")
    extra = ""
    if state.product_ids:
        extra = " UNION SELECT id,name FROM products WHERE id IN ("+",".join(map(str,state.product_ids))+")"
        if state.category_id:
            extra += f" AND category_id={state.category_id}"
    entities = "SELECT k,n FROM b UNION SELECT k,n FROM t"+extra
    if state.comparison=="select_current":
        entities = "SELECT k,n FROM t"
    page = ""
    if state.batch_size:
        if any(type(x) is not int or x < 0 for x in (state.batch_size,state.batch_offset)):
            raise ValueError("批次参数无效")
        page = f" LIMIT {state.batch_size} OFFSET {state.batch_offset}"
    return f"""WITH b(k,n,v) AS ({period(state.baseline)}), t(k,n,v) AS ({period(state.target)}),
        entities AS ({entities})
        SELECT e.k,e.n,{value('b',state.baseline)},{value('t',state.target)}
        FROM entities e LEFT JOIN b ON e.k=b.k LEFT JOIN t ON e.k=t.k ORDER BY e.k{page}"""


class OfflineAnalysis:
    """显式选择的内置查询模式。不会发出模型请求或在模型失败时自动接管。"""
    provider = "templates"
    model = "commerce-rules-v1"
    prompt_version = "none"

    def generate(self, request):
        raise RuntimeError("内置分析模式不允许调用模型")
