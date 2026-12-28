"""首个商品指标只核对全期单品净额。月份、排行等问题不能套用此参考。"""
import re

from ..resource.commerce import VERSION


def product_reference(question, schema):
    """仅对白名单商品编号生成参考 SQL。字段或函数权限不足时跳过。"""
    if schema.info.version != VERSION:
        return None
    match = re.fullmatch(r"(?:请问|查询|统计)?商品([A-Za-z]|[0-9]{1,2})的?净销售额(?:是多少|多少)?[？?。]?",
                         re.sub(r"\s+", "", question))
    required = {"order_items": {"id", "product_id", "paid_cents"}, "products": {"id", "name"},
                "refunds": {"item_id", "cents"}}
    if not match or not {"sum", "coalesce"} <= schema.functions or any(
            not fields <= set(schema.columns.get(t, ())) for t, fields in required.items()):
        return None
    # 关联子查询逐明细扣款，独立于候选常用的先分组再左连接写法。
    return f"""SELECT SUM(i.paid_cents - COALESCE(
        (SELECT SUM(r.cents) FROM refunds r WHERE r.item_id=i.id),0)) AS 净销售额分
        FROM order_items i JOIN products p ON p.id=i.product_id
        WHERE p.name='商品 {match[1].upper()}'"""
