"""修订提示只取授权元数据，不复制驱动异常或用户提供的标识符。"""
from ..resource.dialect import example


def repair_hint(code, schema, function=""):
    """生成一条有限、可操作的建议，由原有 feedback 契约发送。"""
    if code == "DIALECT_MISMATCH":
        expr = example(function, schema, schema.functions)
        return "当前函数与 SQLite 方言不兼容。" + (f"日期或空值表达式请用 {expr}。" if expr else "请使用授权的 SQLite 表达式。")
    reason = {
        "UNKNOWN_ALIAS": "表别名未定义，请使用 FROM 或 JOIN 中声明的别名。",
        "AMBIGUOUS_COLUMN": "字段有歧义，请用表别名限定。",
        "COLUMN_TABLE_MISMATCH": "字段归属不正确，请区分各表的字段。",
        "UNKNOWN_COLUMN": "字段不存在，请核对列名。",
    }[code]
    fields = [f"{t.name}.{c.name}（{c.description}）" for t in schema.spec.tables for c in t.columns]
    return reason + "授权字段为 " + "、".join(fields)


def semantic_hint(code):
    """只描述业务约束，不返回真实值、参考 SQL 或反例数据。"""
    return {
        "DUPLICATED_ORDER_AMOUNT": "先按订单编号汇总退款，再左连接订单，避免重复计算实付。",
        "NET_SALES_MISMATCH": "逐单计算实付减全部退款，保留无退款订单，再按要求汇总。",
        "COUNT_TARGET_MISMATCH": "请统计匹配的退款记录而非连接后的行数，未退款订单计零次。",
        "GRAIN_MISMATCH": "核对分组键、重复行及是否漏掉无退款的订单。",
        "GROUP_BY_MISMATCH": "请按要求输出分组列和统计值，检查列数和分组粒度。",
        "DISTINCT_AMOUNT": "同额订单必须分别累计，不能按金额去重。",
        "DATE_RANGE_MISMATCH": "按下单日核对区间，包含首尾时截止边界应为末日的次日且不含该日。",
        "NULL_POLICY_MISMATCH": "区分空行集、NULL 和零，用户要求保留 NULL 时不要将空合计转为零。",
        "ORDER_BY_MISMATCH": "请按用户指定的键和方向显式排序。",
        "INVALID_ROWS": "请按要求返回整数分或整数笔数，避免将数字转为文本。",
    }.get(code, "请检查统计指标、日期边界和分组粒度。")
