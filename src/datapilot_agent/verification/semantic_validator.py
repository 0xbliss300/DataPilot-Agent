"""区分执行成功和业务核验。风险单独不能证明 SQL 错误。"""
from collections import Counter
from dataclasses import dataclass

from .reference import reference_sql
from .sales import _tokens, _known_templates
from .metrics import METRICS
from ..core.sql_feedback import semantic_hint


@dataclass(frozen=True)
class SemanticDecision:
    verdict: str
    code: str = ""
    hint: str = ""
    confidence: str = "none"


def conflict(code):
    return SemanticDecision("MISMATCH", code, semantic_hint(code), "counterexample")


def mismatch_code(spec, analysis, actual, expected):
    """比较完整行，保留重复行、NULL、整数类型和显式排序语义。"""
    if len(actual.columns) != 1 + bool(spec.dimension):
        return "GROUP_BY_MISMATCH"
    if any(row[-1] is not None and type(row[-1]) is not int for row in actual.rows):
        return "INVALID_ROWS"
    if spec.dimension == "订单编号" and any(type(row[0]) is not int for row in actual.rows):
        return "INVALID_ROWS"
    if Counter(actual.rows) == Counter(expected):
        if spec.sort and (tuple(actual.rows) != tuple(expected) or
                          (analysis.parsed and not analysis.ordered)):
            return "ORDER_BY_MISMATCH"
        return ""
    if any(row[-1] is None for row in (*actual.rows, *expected)) or (not spec.dimension and not actual.rows):
        return "NULL_POLICY_MISMATCH"
    if "COUNT_TARGET_MISMATCH" in analysis.risks:
        return "COUNT_TARGET_MISMATCH"
    if "JOIN_FANOUT" in analysis.risks and spec.metric in ("净销售额", "实付金额"):
        return "DUPLICATED_ORDER_AMOUNT"
    if "DISTINCT_AMOUNT" in analysis.risks:
        return "DISTINCT_AMOUNT"
    if spec.dimension and Counter(r[0] for r in actual.rows) != Counter(r[0] for r in expected):
        return "GRAIN_MISMATCH"
    if spec.period and (spec.metric == "订单数" or "DATE_RANGE_MISMATCH" in analysis.risks):
        return "DATE_RANGE_MISMATCH"
    if spec.metric == "净销售额":
        return "NET_SALES_MISMATCH"
    return "METRIC_MISMATCH"


def validate_semantics(spec, sql, result, analysis, reference, *, business=None, probed=False):
    """调用受控的参考查询回调。无法证明时不给出已核验状态。"""
    if spec is None:
        return SemanticDecision("NOT_APPLICABLE")
    canonical = reference_sql(spec)
    tokens = _tokens(sql)
    if tokens == _tokens(canonical) or (business and business.target and
            business.metric in ("订单数", "净销售额", "实付金额", "退款金额") and
            any(tokens == _tokens(template) for template in _known_templates(business))):
        return SemanticDecision("VERIFIED", confidence="template")
    expected = reference(canonical)
    code = mismatch_code(spec, analysis, result, expected.rows)
    if code:
        return conflict(code)
    # 常量或明显缺少指标来源时，同值不能用于确认主题或证明语义正确。
    sources = METRICS[spec.metric].required_columns
    if (not analysis.parsed or "orders" not in analysis.tables
            or (spec.metric in ("净销售额", "实付金额") and "paid_cents" not in analysis.columns)
            or (spec.metric in ("净销售额", "退款金额") and "cents" not in analysis.columns)
            or (spec.order_id is not None and "id" not in analysis.columns)
            or any(name.split(".")[0] not in analysis.tables for name in sources)
            or (spec.period and "day" not in analysis.columns)
            or (analysis.risks and not probed)):
        return SemanticDecision("UNVERIFIED")
    return SemanticDecision("VERIFIED", confidence="probe" if probed else "reference")
