"""核对同一快照下的双月结果。此模块不执行 SQL。"""
from dataclasses import replace
from decimal import Decimal
import re

from .base import ActionOutput
from .payloads import MonthlyInput
from .results import MonthlyResult, QueryResult
from ..core.context import AgentContext


# 可信表达式同时驱动提示、参考查询和列名。订单数和实付无需读取退款。
_METRICS = {
    "净销售额": ("SUM(o.paid_cents-COALESCE(r.amount,0))", "净销售额分"),
    "退款金额": ("SUM(COALESCE(r.amount,0))", "退款金额分"),
    "实付金额": ("SUM(o.paid_cents)", "实付金额分"),
    "订单数": ("COUNT(*)", "订单数（笔）"),
}


def _columns(target, baseline, unit, metric):
    if not all(re.fullmatch(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])", month) for month in (target, baseline)):
        raise ValueError("请指定有效的年月")
    if target == baseline:
        raise ValueError("请指定两个不同的月份")
    if unit == "经营汇总" and metric in ("经营汇总", "净销售额"):
        return tuple(_METRICS[key] for key in ("净销售额", "订单数", "实付金额", "退款金额"))
    if metric not in _METRICS:
        raise ValueError("不支持的月度指标")
    if unit not in ("月度", "百分比", "数量" if metric == "订单数" else "金额"):
        raise ValueError("不支持的月度统计单位")
    return (_METRICS[metric],)


def monthly_prompt(target: str, baseline: str, unit: str, metric: str = "净销售额") -> str:
    """按白名单生成两月原始值要求，非法月份或口径抛 ValueError。"""
    columns = _columns(target, baseline, unit, metric)
    expressions = "、".join(expr for expr, _ in columns)
    join = ""
    if metric in ("净销售额", "退款金额", "经营汇总"):
        join = "退款先按订单汇总为 r(order_id,amount) 再左连接。"
    scale = "笔" if metric == "订单数" else "分"
    if unit == "经营汇总":
        scale = "金额为分、订单数为笔"
    return (f"按下单月统计{metric}（{scale}），从 orders o "
            f"使用 substr(o.day,1,7) IN ('{baseline}','{target}') 筛选并按月份分组。"
            f"{join}依次输出 substr(o.day,1,7)、{expressions}，不计算变化率。")


def period_sql(metric, start, end, dimensions=()):
    """单月及分组参考查询，日期使用已解析的左闭右开区间，列来自固定白名单。"""
    expression = _METRICS[metric][0]
    cte = join = ""
    if metric in ("净销售额", "退款金额"):
        cte = "WITH r AS (SELECT order_id, SUM(cents) AS amount FROM refunds GROUP BY order_id)"
        join = "LEFT JOIN r ON r.order_id=o.id"
    group = {(): "", ("日期",): "o.day", ("月份",): "substr(o.day,1,7)"}[dimensions]
    select = f"{group}, " if group else ""
    suffix = " GROUP BY 1 ORDER BY 1" if group else ""
    return (f"{cte} SELECT {select}{expression} FROM orders o {join} "
            f"WHERE o.day >= '{start.isoformat()}' AND o.day < '{end.isoformat()}'{suffix}").strip()


def reference_sql(target: str, baseline: str, unit: str, metric: str = "净销售额") -> str:
    """按下单月返回整数分或订单笔数，非法月份或口径抛 ValueError。"""
    columns = _columns(target, baseline, unit, metric)
    expressions = ", ".join(f"{expr} AS {name}" for expr, name in columns)
    cte = join = ""
    if metric in ("净销售额", "退款金额", "经营汇总"):
        cte = "WITH r AS (SELECT order_id, SUM(cents) AS amount FROM refunds GROUP BY order_id)"
        join = "LEFT JOIN r ON r.order_id=o.id"
    return f"""
        {cte}
        SELECT substr(o.day,1,7) AS 月份, {expressions}
        FROM orders o {join}
        WHERE substr(o.day,1,7) IN ('{target}','{baseline}')
        GROUP BY 1 ORDER BY 1"""


def select_monthly(candidate: QueryResult | None, reference: QueryResult) -> tuple[QueryResult, str]:
    """按月份与整数指标核对，允许别名和行序不同，保留重复行。"""
    if candidate is not None and len(candidate.columns) == len(reference.columns):
        if all(len(row) == len(reference.columns) and row and isinstance(row[0], str)
               and all(type(value) is int for value in row[1:]) for row in candidate.rows):
            rows = tuple(sorted(candidate.rows))
            if rows == tuple(sorted(reference.rows)):
                return replace(candidate, columns=reference.columns, rows=rows), "model"
    return reference, "fallback"


class MonthlyAction:
    name = "monthly"

    def run(self, context: AgentContext, payload: MonthlyInput) -> ActionOutput[MonthlyResult]:
        """选择核对后的结果并计算摘要，缺月不补零，参数无效返回失败。"""
        try:
            columns = _columns(payload.target, payload.baseline, payload.unit, payload.metric)
        except ValueError as exc:
            return ActionOutput.failure("INVALID_INPUT", str(exc))
        result, source = select_monthly(payload.candidate, payload.reference)
        width = 1 + len(columns)
        if len(result.columns) != width or any(
            len(row) != width or row[0] not in (payload.target, payload.baseline)
            or any(v is not None and type(v) is not int for v in row[1:]) for row in result.rows
        ):
            return ActionOutput.failure("INVALID_INPUT", "月度参考查询的列或指标不符合口径")
        by_month = {row[0]: row[1:] for row in result.rows}
        if len(by_month) != len(result.rows):
            return ActionOutput.failure("INVALID_INPUT", "月度参考查询包含重复月份")
        delta = rate = None
        if len(by_month) == 2:
            base = by_month[payload.baseline][0]
            current = by_month[payload.target][0]
            if base is not None and current is not None:
                delta = current - base
                # 保留原始比例，仅在生成摘要时按百分比舍入。
                rate = Decimal(delta) / base if base > 0 else None
        summary = _summary(payload, by_month, delta, rate)
        count = payload.metric == "订单数"
        return ActionOutput.success(MonthlyResult(result, source, summary, None if count else delta, rate,
                                                  delta if count else None))


def _summary(payload, by_month, delta, rate):
    target, baseline, unit = payload.target, payload.baseline, payload.unit
    metric = payload.metric
    if len(by_month) < 2:
        missing = "、".join(m for m in (baseline, target) if m not in by_month)
        return f"{metric}缺少月份数据（{missing}），无法比较。"
    if unit == "月度":
        return ""
    if delta is None:
        return f"{metric}数据不完整，无法比较。"
    if unit == "百分比" and rate is None:
        return f"基准月{metric}非正，无法计算常规变化率。"
    if unit != "经营汇总":
        if unit == "百分比":
            change = f"{rate:+.2%}"
        elif metric == "订单数":
            change = f"{delta:+d} 笔"
        elif payload.display_unit == "元":
            change = f"{Decimal(delta)/100:+.2f} 元"
        else:
            change = f"{delta:+d} 分"
        if payload.include_rate and unit != "百分比":
            change += f"（{rate:+.2%}）" if rate is not None else "（基准月非正，无法计算常规变化率）"
        return f"{target} 相比 {baseline} {metric}变化为 {change}。"

    net, n, paid, refund = by_month[baseline]
    net2, n2, paid2, refund2 = by_month[target]
    if None in (*by_month[baseline], *by_month[target]) or n <= 0 or n2 <= 0:
        return "金额数据不完整，无法比较。"
    rate_text = f"（{rate:+.2%}）" if rate is not None else ""
    return (f"{target} 相比 {baseline}，净销售额从 {Decimal(net)/100:.2f} 元变为 {Decimal(net2)/100:.2f} 元，"
            f"变化 {Decimal(delta)/100:+.2f} 元{rate_text}。订单从 {n} 单变为 {n2} 单，"
            f"平均每单实付从 {Decimal(paid)/n/100:.2f} 元变为 {Decimal(paid2)/n2/100:.2f} 元。"
            f"实付总额变化 {Decimal(paid2-paid)/100:+.2f} 元，退款从 {Decimal(refund)/100:.2f} 元变为 {Decimal(refund2)/100:.2f} 元，"
            f"对净额的影响为 {Decimal(refund-refund2)/100:+.2f} 元。仅凭订单和退款记录无法判断订单量变化的原因。")
