"""SQLite 方言建议仅用于提示和诊断，不能扩展执行授权。"""

_ALTERNATIVES = {
    "to_char": (("substr", "substr(day,1,7)"), ("strftime", "strftime('%Y-%m',day)")),
    "date_format": (("strftime", "strftime('%Y-%m',day)"), ("substr", "substr(day,1,7)")),
    "year": (("strftime", "strftime('%Y',day)"), ("substr", "substr(day,1,4)")),
    "month": (("strftime", "strftime('%m',day)"), ("substr", "substr(day,6,2)")),
    "nvl": (("coalesce", "coalesce(表达式,0)"), ("ifnull", "ifnull(表达式,0)")),
}
FOREIGN_FUNCTIONS = frozenset(_ALTERNATIVES)


def example(name, schema, functions):
    """按授权返回日期或空值表达式，无合适替代时不推测。"""
    if name != "nvl" and "day" not in schema.columns.get("orders", ()):
        return ""
    return next((expr for fn, expr in _ALTERNATIVES[name] if fn in functions), "")
