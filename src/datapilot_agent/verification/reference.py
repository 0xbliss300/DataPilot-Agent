"""可信参考查询只接受封闭指标、数值订单号及已解析日期。执行权留在 SQLAction。"""
from .metrics import METRICS
from .semantic_spec import SemanticSpec
from ..action.monthly_action import period_sql


def reference_sql(spec: SemanticSpec):
    """生成只读参考表达式。所有结构片段来自内部白名单。"""
    if (spec.period and spec.order_id is None and spec.dimension in ("", "月份", "日期")
            and spec.metric in ("净销售额", "订单数", "退款金额", "实付金额")
            and spec.empty_policy == METRICS[spec.metric].empty_policy and not spec.sort):
        return period_sql(spec.metric, spec.period.start, spec.period.end,
                          (spec.dimension,) if spec.dimension else ())
    group = {"": "", "订单编号": "o.id", "月份": "substr(o.day,1,7)", "日期": "o.day"}[spec.dimension]
    cte = join = ""
    expression = METRICS[spec.metric].expression
    if spec.metric in ("净销售额", "退款金额"):
        cte = "WITH r AS (SELECT order_id, SUM(cents) AS amount FROM refunds GROUP BY order_id) "
        join = " LEFT JOIN r ON r.order_id=o.id"
    elif spec.metric in ("退款次数", "退款订单数"):
        join = " LEFT JOIN refunds r ON r.order_id=o.id"
    where = []
    if spec.period:
        where.append(f"o.day >= '{spec.period.start.isoformat()}' AND o.day < '{spec.period.end.isoformat()}'")
    if spec.order_id is not None:
        if type(spec.order_id) is not int:
            raise ValueError("订单编号必须是整数")
        where.append(f"o.id = {spec.order_id}")
    if spec.empty_policy == "ZERO" and METRICS[spec.metric].unit == "分":
        expression = f"COALESCE({expression},0)"
    projection = f"{group}, " if group else ""
    suffix = " WHERE " + " AND ".join(where) if where else ""
    if group:
        suffix += " GROUP BY 1 ORDER BY 1" + (" DESC" if spec.sort == "DESC" else "")
    return f"{cte}SELECT {projection}{expression} FROM orders o{join}{suffix}"
