"""演示库授权范围。提示和 SQLite 授权回调共用字段定义。"""


class SchemaResource:
    columns = {"orders": ("id", "day", "paid_cents"), "refunds": ("order_id", "cents")}
    rules = (
        "order_id 对应 orders.id。",
        "日期按下单日，订单均已支付，金额单位为分。",
        "退款均成功，订单净额为实付减去该订单全部退款，未退款按零扣除。",
        "一笔订单可多次退款，净销售额按下单日归属，未记录退款时间。",
    )

    @classmethod
    def tables(cls):
        """按训练字段顺序返回授权表签名。"""
        return [f"{name}({','.join(columns)})" for name, columns in cls.columns.items()]
