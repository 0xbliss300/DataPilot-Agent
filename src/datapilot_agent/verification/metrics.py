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
