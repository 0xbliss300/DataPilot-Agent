"""仅使用内置销售指标。金额为整数分，退款按订单归属。"""
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class MetricSpec:
    unit: str
    grain: str
    required_columns: tuple[str, ...]
    expression: str
    label: str
    hint: str
    empty_policy: str = "NULL"
    per_order: str = ""


METRICS = MappingProxyType({
    "订单数": MetricSpec("笔", "订单", ("orders.id",), "COUNT(*)", "订单数（笔）",
                       "按订单计数，每笔订单只计一次。", "ZERO"),
    "实付金额": MetricSpec("分", "订单", ("orders.paid_cents",), "SUM(o.paid_cents)", "实付金额分",
                         "只汇总订单实付金额，同额的不同订单分别计入。"),
    "净销售额": MetricSpec("分", "订单", ("orders.id", "orders.paid_cents", "refunds.order_id", "refunds.cents"),
                         "SUM(o.paid_cents-COALESCE(r.amount,0))", "净销售额分",
                         "按订单编号预汇总退款再左连接订单。每单实付仅计一次，减去该单全部退款，未退款减零。",
                         per_order="o.paid_cents-COALESCE(r.amount,0)"),
    "退款金额": MetricSpec("分", "退款记录", ("orders.id", "refunds.order_id", "refunds.cents"),
                         "SUM(COALESCE(r.amount,0))", "退款金额分", "汇总每笔退款金额，按订单归属。"),
    "退款次数": MetricSpec("次", "退款记录", ("orders.id", "refunds.order_id"), "COUNT(r.order_id)", "退款次数",
                         "只计匹配的退款记录，未匹配订单退款次数为零。", "ZERO"),
    "退款订单数": MetricSpec("笔", "订单", ("orders.id", "refunds.order_id"), "COUNT(DISTINCT r.order_id)",
                          "退款订单数", "只统计有退款的订单，按订单编号去重。", "ZERO"),
})


@dataclass(frozen=True)
class CommerceMetric:
    """模型只返回可核对的原始列。金额和比率统一由展示层格式化。"""
    aliases: tuple[str, ...]
    groups: tuple[str, ...]
    fields: str
    formula: str
    format: str
    empty: str = "无记录"
    additive: bool = True
    version: str = "commerce-v1"
    time_basis: str = "下单日"


_ITEM = ("product", "category")
_USER = ("user", "region")
COMMERCE_METRICS = MappingProxyType({
    "quantity": CommerceMetric(("销量","销售件数","售出件数"), ("product",), "件数", "合计已支付明细数量", "件"),
    "unsold": CommerceMetric(("没有销量","无销量","未售出","零销量"), ("product",), "", "期间内不存在已支付明细", ""),
    "net": CommerceMetric(("净销售额","净额"), (*_ITEM,"category_month"), "净额分", "明细实付减该明细全部成功退款", "元"),
    "paid": CommerceMetric(("实付金额","实付"), _ITEM, "实付分", "明细实付之和，不再乘件数", "元"),
    "refund": CommerceMetric(("退款金额","退款额"), _ITEM, "退款分", "先按明细汇总成功退款，未退款为零", "元"),
    "share": CommerceMetric(("净额占比","贡献","销售额占比"), ("category",), "净额分", "品类净额除以同期总净额", "%","不可计算",False),
    "amount_rate": CommerceMetric(("退款金额率","金额退款率"), ("category",), "退款分、实付分", "退款金额除以实付金额", "%","不可计算",False),
    "order_rate": CommerceMetric(("退款订单率","订单退款率"), ("category",), "退款订单数、订单数", "品类内有退款订单数除以该品类订单数，均去重", "%","不可计算",False),
    "orders": CommerceMetric(("订单数","订单量"), _ITEM, "去重订单数", "按本组订单编号去重", "笔","零",False),
    "buyers": CommerceMetric(("购买人数","购买用户","买家数","下单人数"), (*_ITEM,*_USER), "购买人数", "按本组用户编号去重", "人","零",False),
    "avg": CommerceMetric(("客单价",), _USER, "实付分、订单数", "订单实付合计除以订单数", "元/单","不可计算",False),
    "combined": CommerceMetric(("购买人数和客单价","购买人数与客单价"), _USER, "购买人数、实付分、订单数", "用户去重，同时返回订单实付合计与订单数", "人、元/单","零人，客单价不可计算",False),
    "repeat": CommerceMetric(("复购人数","复购用户"), ("user",), "复购人数", "期内至少两单的用户数", "人","零",False),
    "repeat_rate": CommerceMetric(("期间复购率","复购率"), ("user",), "复购人数、购买人数", "期内至少两单的用户数除以购买人数", "%","不可计算",False),
    "trend": CommerceMetric(("走势","趋势","环比","月度经营分析"), ("trend",), "实付分、退款分、净额分、订单数",
                            "按下单月汇总四项，变化额为本月减上月，变化率再除以上月值", "元、笔、%","缺数据",False),
})
