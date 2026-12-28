"""单月结构化销售口径核验。无法确认的自由查询不获得业务快照写入资格。"""
from datetime import timedelta
import re

from ..action.monthly_action import period_sql
from ..core.sql_precheck import _tokenize

UNVERIFIED = "查询口径尚未充分核验，请结合明细确认。"


def _tokens(sql):
    # 忽略注释和大小写，不把字符串内容误认成表、列或运算符。
    return tuple((t.kind, t.value if t.kind == "STRING" else t.value.lower())
                 for t in _tokenize(sql.rstrip().removesuffix(";")))


def _known_templates(state):
    """已知安全模板无需再次访问业务库。"""
    target = state.target
    yield period_sql(state.metric, target.start, target.end, state.dimensions)
    if state.dimensions:
        return
    where = f"day >= '{target.start}' AND day < '{target.end}'"
    if state.metric == "订单数":
        yield "SELECT COUNT(*) FROM orders WHERE " + where
    elif state.metric == "实付金额":
        yield "SELECT SUM(paid_cents) FROM orders WHERE " + where
    elif state.metric == "净销售额":
        for alias in ("total", "cents"):
            yield (f"WITH r AS (SELECT order_id, SUM(cents) AS {alias} FROM refunds GROUP BY order_id) "
                   f"SELECT SUM(o.paid_cents - COALESCE(r.{alias}, 0)) "
                   f"FROM orders o LEFT JOIN r ON o.id = r.order_id "
                   f"WHERE o.day >= '{target.start}' AND o.day < '{target.end}'")


def verify_period(state, sql, result, reference):
    """True 表示模板或同快照核对通过，False 表示冲突，None 表示不具备验证条件。"""
    if not state or not state.target or state.baseline or state.dimensions not in ((), ("日期",), ("月份",)):
        return None
    tokens = _tokens(sql)
    names = {v for k, v in tokens if k in ("WORD", "IDENT")}
    if "orders" not in names:
        return False if "refunds" in names else None
    required = {"订单数": {"count"}, "实付金额": {"paid_cents", "sum"},
                "退款金额": {"refunds", "cents", "sum"},
                "净销售额": {"paid_cents", "refunds", "cents", "sum"}}.get(state.metric)
    if not required:
        return None
    if not required <= names or "day" not in names or len(result.columns) != 1 + len(state.dimensions):
        return False
    if any(row[-1] is not None and type(row[-1]) is not int for row in result.rows):
        return False
    if any(tokens == _tokens(template) for template in _known_templates(state)):
        return True
    # 显式的错误日期即使碰巧返回相同数字，也不能作为目标月份的证据。
    target = state.target
    dates = [v for k, v in tokens if k == "STRING" and re.fullmatch(r"\d{4}-\d\d(?:-\d\d)?", v)]
    if not dates:
        return None
    first, end = target.start.isoformat(), target.end.isoformat()
    last = (target.end - timedelta(days=1)).isoformat()
    if any(len(d) == 10 for d in dates):
        # 相同样例值不能证明边界正确。检查简单日期比较的闭开端点。
        expected_date = {">=": first, ">": None, "<": end, "<=": last}
        for i, (kind, literal) in enumerate(tokens):
            if kind != "STRING" or literal not in dates or not i:
                continue
            op = tokens[i - 1][1]
            if op == "=" and i >= 2 and tokens[i - 2][1] in ("<", ">"):
                op = tokens[i - 2][1] + op
            if op in expected_date and literal != expected_date[op]:
                return False
            if i >= 3 and tokens[i - 3][1] == "between" and literal != last:
                return False
        if first not in dates or any(d not in (first, end, last) for d in dates):
            return False
        if not (end in dates or last in dates):
            return None
    elif min(dates) != target.month or max(dates) != last[:7]:
        return False
    if state.metric in ("净销售额", "退款金额") and "group" not in names:
        # 不能证明一对多关联粒度。保留 F/H/I 的探针策略及修订统计。
        return None
    expected = reference(period_sql(state.metric, target.start, target.end, state.dimensions))
    return (len(result.columns) == len(expected.columns)
            and sorted(result.rows, key=repr) == sorted(expected.rows, key=repr))
