"""对已通过安全预检的候选做只读 AST 分析。风险提示不是授权依据。"""
from dataclasses import dataclass
from datetime import timedelta

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from .semantic_spec import SemanticSpec


@dataclass(frozen=True)
class Analysis:
    risks: tuple[str, ...] = ()
    parsed: bool = True
    ordered: bool = False
    tables: frozenset[str] = frozenset()
    columns: frozenset[str] = frozenset()

    @property
    def score(self):
        return min(1., .55 * len(self.risks))


def analyze(sql: str, spec: SemanticSpec) -> Analysis:
    """只检查当前 SELECT 的连接与聚合，嵌套查询交结果验证。解析失败保留原执行路径。"""
    try:
        tree = parse_one(sql, read="sqlite")
    except (SqlglotError, RecursionError, ValueError, TypeError):
        return Analysis(parsed=False)
    if not isinstance(tree, exp.Select):
        return Analysis(parsed=False)
    tables = frozenset(t.name.lower() for t in tree.find_all(exp.Table))
    columns = frozenset(c.name.lower() for c in tree.find_all(exp.Column))
    risk = []
    if not spec.dimension and not tree.find(exp.AggFunc):
        risk.append("METRIC_MISMATCH")
    joins = tree.args.get("joins", ())
    refunds = [j for j in joins if isinstance(j.this, exp.Table) and j.this.name.lower() == "refunds"]
    if refunds and spec.metric in ("净销售额", "订单数", "实付金额"):
        risk.append("JOIN_FANOUT")
    if spec.include_zero and any(j.side != "LEFT" for j in refunds):
        risk.append("GRAIN_MISMATCH")
    where = tree.args.get("where")
    for join in refunds:
        if join.side == "LEFT" and where and any(c.table.lower() == join.this.alias_or_name.lower()
                                                for c in where.find_all(exp.Column)):
            risk.append("LEFT_JOIN_FILTERED")
    for aggregate in tree.find_all(exp.AggFunc):
        if aggregate.find_ancestor(exp.Select) is not tree:
            continue
        if isinstance(aggregate, exp.Count) and isinstance(aggregate.this, exp.Star) and refunds and (
                spec.metric == "退款次数" or spec.distinct):
            risk.append("COUNT_TARGET_MISMATCH")
        if isinstance(aggregate, exp.Sum) and isinstance(aggregate.this, exp.Distinct):
            risk.append("DISTINCT_AMOUNT")
    if spec.period and "day" not in columns:
        risk.append("DATE_RANGE_MISMATCH")
    if spec.period:
        start, end = spec.period.start, spec.period.end
        last = end - timedelta(days=1)
        bounds = {exp.GTE: start, exp.GT: start - timedelta(days=1) if start.year > 1 else None,
                  exp.LT: end, exp.LTE: last, exp.EQ: start if start == last else None}
        for node in tree.find_all(*bounds, exp.Between):
            if not isinstance(node.this, exp.Column) or node.this.name.lower() != "day":
                continue
            pairs = ((node.args["low"], start), (node.args["high"], last)) if isinstance(
                node, exp.Between) else ((node.expression, bounds[type(node)]),)
            if any(isinstance(value, exp.Literal) and value.this != str(bound) for value, bound in pairs):
                risk.append("DATE_RANGE_MISMATCH")
    if spec.empty_policy == "NULL" and any(isinstance(c.this, exp.Sum) for c in tree.find_all(exp.Coalesce)):
        risk.append("NULL_POLICY_MISMATCH")
    if spec.dimension and len(tree.expressions) == 1 and not tree.is_star:
        risk.append("GROUP_BY_MISMATCH")
    ordered = bool(tree.args.get("order"))
    if spec.sort and not ordered:
        risk.append("ORDER_BY_MISMATCH")
    return Analysis(tuple(dict.fromkeys(risk)), True, ordered, tables, columns)
