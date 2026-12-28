"""固定联调问题。预期行仅由评测端使用。"""
import json

CASES = [
    ("count", "统计订单总数。", [(3,)]),
    ("group", "按月统计订单数和实付金额，依次返回月份、订单数、实付金额分，按月份升序。", [("2025-03", 2, 15000), ("2025-04", 1, 7000)]),
    ("refund", "2025年3月净销售额是多少，单位分", [(13500,)]),
    ("empty", "列出2025年2月所有订单的订单编号，按编号升序。", []),
    ("repair", "统计订单总数。", [(3,)]),
]
FEEDBACK = dict(previous_sql="SELECT COUNT(missing) FROM orders", code="UNKNOWN_COLUMN", hint="请检查字段名")


def question(key, text):
    if key == "repair":
        return "请修正上次查询：" + json.dumps(FEEDBACK, ensure_ascii=False) + "\n问题：" + text
    return text
