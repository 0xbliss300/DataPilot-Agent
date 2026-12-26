"""核对同一快照下的双月结果。此模块不执行 SQL。"""
from dataclasses import replace
from decimal import Decimal
import re

from .base import ActionOutput
from .payloads import MonthlyInput
from .results import MonthlyResult, QueryResult
from ..core.context import AgentContext


def _validate(target, baseline, unit):
    if not all(re.fullmatch(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])", month) for month in (target, baseline)):
        raise ValueError("请指定有效的年月")
    if target == baseline:
        raise ValueError("请指定两个不同的月份")
    if unit not in ("月度", "经营汇总", "百分比", "金额"):
        raise ValueError("不支持的月度统计单位")


def monthly_prompt(target: str, baseline: str, unit: str) -> str:
    """根据两个合法年月生成业务要求，参数无效抛出 ValueError。"""
    _validate(target, baseline, unit)
    # 明确指标表达式和离散月份，避免跨年推算错误。连接与分组由模型生成。
    extra = "、COUNT(*)、SUM(o.paid_cents)、SUM(COALESCE(t.r,0))" if unit == "经营汇总" else ""
    return (f"按月汇总订单，月份只取{baseline}、{target}，"
            f"使用 substr(o.day,1,7) IN ('{baseline}','{target}') 筛选并按月份分组。"
            "退款先按订单汇总为 r 再左连接。依次输出 substr(o.day,1,7)、"
            f"SUM(o.paid_cents-COALESCE(t.r,0)){extra}。")


def reference_sql(target: str, baseline: str, unit: str) -> str:
    """按订单合并退款，返回金额以分计的参考查询，参数无效抛出 ValueError。"""
    _validate(target, baseline, unit)
    extra = (", COUNT(*) AS 订单数, SUM(o.paid_cents) AS 实付分, "
             "SUM(COALESCE(r.amount,0)) AS 退款分") if unit == "经营汇总" else ""
    return f"""
        WITH r AS (SELECT order_id, SUM(cents) AS amount FROM refunds GROUP BY order_id)
        SELECT substr(o.day,1,7) AS 月份, SUM(o.paid_cents-COALESCE(r.amount,0)) AS 净销售额分{extra}
        FROM orders o LEFT JOIN r ON r.order_id=o.id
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
            _validate(payload.target, payload.baseline, payload.unit)
        except ValueError as exc:
            return ActionOutput.failure("INVALID_INPUT", str(exc))
        result, source = select_monthly(payload.candidate, payload.reference)
        width = 5 if payload.unit == "经营汇总" else 2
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
        return ActionOutput.success(MonthlyResult(result, source, summary, delta, rate))


def _summary(payload, by_month, delta, rate):
    target, baseline, unit = payload.target, payload.baseline, payload.unit
    if unit == "月度":
        return ""
    if len(by_month) < 2:
        return "缺少月份数据，无法比较。"
    if delta is None:
        return "金额数据不完整，无法比较。"
    if unit == "百分比" and rate is None:
        return "基准月净销售额非正，无法计算常规变化率。"
    if unit != "经营汇总":
        change = f"{rate:+.2%}" if unit == "百分比" else f"{delta:+d} 分"
        return f"{target} 相比 {baseline} 净销售额变化为 {change}。"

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
