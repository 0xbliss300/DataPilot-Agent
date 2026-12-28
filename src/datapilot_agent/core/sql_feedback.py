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
