"""执行已确认的两月净销售额口径。"""
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ClarifyAction:
    target: str
    baseline: str
    unit: str

    @classmethod
    def from_match(cls, match, unit):
        """从已校验年月构造查询键，同年省略的年份取目标年。"""
        return cls(f"{int(match[1]):04d}-{int(match[2]):02d}",
                   f"{int(match[3] or match[1]):04d}-{int(match[4]):02d}", unit)

    def prompt(self):
        """只传业务要求，不传验证 SQL 或标准答案。"""
        if self.target == self.baseline:
            raise ValueError("请指定两个不同的月份")
        # 明确指标表达式和离散月份，避免跨年推算错误。连接与分组由模型生成。
        extra = "、COUNT(*)、SUM(o.paid_cents)、SUM(COALESCE(t.r,0))" if self.unit == "经营汇总" else ""
        return (f"按月汇总订单，月份只取{self.baseline}、{self.target}，"
                f"使用 substr(o.day,1,7) IN ('{self.baseline}','{self.target}') 筛选并按月份分组。"
                "退款先按订单汇总为 r 再左连接。依次输出 substr(o.day,1,7)、"
                f"SUM(o.paid_cents-COALESCE(t.r,0)){extra}。")

    def run(self, agent, state, span, candidate, *, clock=None):
        """一次查询两个自然月，按订单合并退款，缺失月份不补零。"""
        if self.target == self.baseline:
            raise ValueError("请指定两个不同的月份")
        # 仅插入上方整数格式化得到的年月，原始问题不进入 SQL。
        extra = (", COUNT(*) AS 订单数, SUM(o.paid_cents) AS 实付分, "
                 "SUM(COALESCE(r.amount,0)) AS 退款分") if self.unit == "经营汇总" else ""
        sql = f"""
            WITH r AS (SELECT order_id, SUM(cents) AS amount FROM refunds GROUP BY order_id)
            SELECT substr(o.day,1,7) AS 月份, SUM(o.paid_cents-COALESCE(r.amount,0)) AS 净销售额分{extra}
            FROM orders o LEFT JOIN r ON r.order_id=o.id
            WHERE substr(o.day,1,7) IN ('{self.target}','{self.baseline}')
            GROUP BY 1 ORDER BY 1"""
        team = getattr(agent, "team", None)
        if team is not None:
            result = team._run_action(
                "sql",
                sql,
                lambda: agent.action.run(agent.context, sql, state=state, span=span, clock=clock),
            )
        else:
            result = agent.action.run(agent.context, sql, state=state, span=span, clock=clock)
        if result.status != "success":
            state.stop_reason = result.error_code
            raise ValueError(result.message)
        from ..agents.verifier import VerifierAgent
        with span("monthly.verify", agent="VerifierAgent") as event:
            data, state.monthly_source = VerifierAgent.select_monthly(candidate, result.data)
            event.update(monthly_source=state.monthly_source, approved=state.monthly_source == "model",
                         reason="UNAVAILABLE" if candidate is None else
                         "MATCH" if state.monthly_source == "model" else "MISMATCH")
        with span("render", agent="RenderAction"):
            agent.context.budget.check(clock() if clock else None)
            table = agent.renderer.run(data)
            agent.context.budget.check(clock() if clock else None)
        if self.unit == "经营汇总":
            return table + "\n" + self.summary(data.rows)
        if self.unit == "月度":
            return table
        amounts = dict(data.rows)
        base, current = amounts.get(self.baseline), amounts.get(self.target)
        if base is None or current is None:
            return table + "\n缺少月份数据，无法比较。"
        delta = current - base
        if self.unit == "百分比" and base <= 0:
            return table + "\n基准月净销售额非正，无法计算常规变化率。"
        change = f"{Decimal(delta) / base:+.2%}" if self.unit == "百分比" else f"{delta:+d} 分"
        return table + f"\n{self.target} 相比 {self.baseline} 净销售额变化为 {change}。"

    def summary(self, rows):
        """金额只取自本次汇总结果，缺月、非正基数不推算变化率。"""
        by_month = {row[0]: row[1:] for row in rows}
        if self.target not in by_month or self.baseline not in by_month:
            return "缺少月份数据，无法比较。"
        net, n, paid, refund = by_month[self.baseline]
        net2, n2, paid2, refund2 = by_month[self.target]
        if None in (*by_month[self.baseline], *by_month[self.target]):
            return "金额数据不完整，无法比较。"
        change = net2 - net
        rate = f"（{Decimal(change)/net:+.2%}）" if net > 0 else ""
        return (f"{self.target} 相比 {self.baseline}，净销售额从 {net/100:.2f} 元变为 {net2/100:.2f} 元，"
                f"变化 {change/100:+.2f} 元{rate}。订单从 {n} 单变为 {n2} 单，"
                f"平均每单实付从 {paid/n/100:.2f} 元变为 {paid2/n2/100:.2f} 元。"
                f"实付总额变化 {(paid2-paid)/100:+.2f} 元，退款从 {refund/100:.2f} 元变为 {refund2/100:.2f} 元，"
                f"对净额的影响为 {(refund-refund2)/100:+.2f} 元。仅凭订单和退款记录无法判断订单量变化的原因。")
