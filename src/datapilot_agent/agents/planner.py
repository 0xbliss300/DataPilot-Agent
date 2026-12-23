"""执行主模型的月度指标计划。只接受已授权的指标和自然月。"""
import re
from ..core.agent import Agent

FIELDS = {
    "net": ("净销售额", "SUM(o.paid_cents-COALESCE(t.r,0))"),
    "orders": ("订单数", "COUNT(*)"),
    "refunds": ("退款金额", "SUM(COALESCE(t.r,0))"),
    "paid": ("实付金额", "SUM(o.paid_cents)"),
}


def month_index(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", value):
        raise RuntimeError("计划月份无效，请指定完整年月。")
    return int(value[:4])*12 + int(value[-2:])-1


def month(i):
    return f"{i//12:04d}-{i%12+1:02d}"


class PlannerAgent(Agent):
    def __init__(self, client, tool, emit, results):
        self.client, self.tool, self.emit, self.results = client, tool, emit, results
        self.replans = 0

    def receive(self, plan):
        """接收主模型选择的指标顺序，保留成功步骤，失败时仅调整未完成任务。"""
        if set(plan) != {"start", "end", "steps"}:
            raise RuntimeError("计划字段不完整")
        start, end = month_index(plan["start"]), month_index(plan["end"])
        steps = plan["steps"]
        if (not 0 <= end-start < 24 or not isinstance(steps, list) or not 1 <= len(steps) <= 4
                or any(not isinstance(s, str) or s not in FIELDS for s in steps)
                or len(set(steps)) != len(steps)):
            raise RuntimeError("请指定至多 24 个连续月份和不重复的指标。")
        months = [month(i) for i in range(start, end+1)]
        self.emit("PlannerAgent", f"{months[0]} 至 {months[-1]} · " +
                  " → ".join(FIELDS[s][0] for s in steps) + " → 核对与汇总")
        values = {}
        for i, key in enumerate(steps, 1):
            self.emit("Executor", f"{i}/{len(steps)} · 按月统计{FIELDS[key][0]}")
            data = self.query(key, months)
            if data is None:
                data = self.replan(key, months)
            if data is None:
                raise RuntimeError("重新规划后仍未取得完整月度数据，已停止。请核对下方查询。")
            values[key] = data
            self.emit("VerifierAgent", f"{FIELDS[key][0]} · {len(data)} 个月，月份和数值格式通过")
        if {"net", "paid", "refunds"} <= values.keys():
            if any(values["net"][m] != values["paid"][m]-values["refunds"][m] for m in months):
                raise RuntimeError("实付减退款与净销售额不一致，已停止汇总。")
            self.emit("VerifierAgent", "逐月核对通过：实付减退款等于净销售额")
        self.emit("PlannerAgent", "计划完成，按已查询数据汇总")
        return self.summary(values, months)

    def query(self, key, months, alternate=False):
        if len(self.results) >= 8:
            raise RuntimeError("已达八次计划查询上限，未完成的指标无法确认。")
        label, expr = FIELDS[key]
        dates = ",".join(f"'{m}'" for m in months)
        group = "substr(o.day,1,7)"
        condition = f"{group} IN ({dates})"
        if alternate:
            condition = f"o.day>='{months[0]}-01' AND o.day<'{month(month_index(months[-1])+1)}-01'"
        join = "退款先按订单汇总为 r 再左连接为 t，无退款按零。" if key in ("net", "refunds") else "只查 orders o。"
        q = (f"按月统计{label}，使用 {condition} 筛选并按月份分组。{join}"
             f"依次输出 {group}、{expr}，每月一行。")
        result = self.send(self.tool, q)
        self.results.append(result)
        if result["reason"] not in ("SUCCESS", "BUDGET_EXHAUSTED", "REPEATED_ERROR", "QUERY_LIMIT"):
            raise RuntimeError(result["reply"] or "工具拒绝，停止计划")
        rows = (result["table"] or {}).get("rows", [])
        if (len(rows) != len(months) or any(len(r) != 2 or r[0] not in months or
                not re.fullmatch(r"-?[0-9]+", r[1] or "") for r in rows)):
            return None
        values = {m: int(v) for m, v in rows}
        return values if len(values) == len(months) else None

    def replan(self, key, months):
        if self.replans >= 2:
            return None
        self.replans += 1
        reason = self.results[-1]["reason"]
        if reason == "SUCCESS":
            reason = "列数、数值或月份覆盖不符"
        self.emit("Replanning", f"{reason} · 保留已完成步骤，请主模型调整{FIELDS[key][0]}查询")
        msg, _ = self.client.complete([dict(role="user", content=(
            f"{months[0]} 至 {months[-1]} 按月统计{FIELDS[key][0]}失败，原因为{reason}。"
            "请选择新策略，仅返回英文单词 RANGE（改用起止日期）或 SPLIT（分成两段）。"))], tools=False)
        strategy = msg["content"].strip().upper()
        if strategy == "SPLIT" and len(months) > 1:
            self.emit("PlannerAgent", "新计划 · 拆分为两个时间段，再合并结果")
            mid = len(months)//2
            left = self.query(key, months[:mid], True)
            right = self.query(key, months[mid:], True)
            return left | right if left and right else None
        if strategy not in ("RANGE", "SPLIT"):
            raise RuntimeError("主模型未返回有效的重新规划策略。")
        self.emit("PlannerAgent", "新计划 · 使用左闭右开的日期区间")
        return self.query(key, months, True)

    @staticmethod
    def summary(values, months):
        lines = []
        for key, data in values.items():
            total = sum(data.values())
            lines.append(FIELDS[key][0] + (f" {total} 单" if key == "orders" else f" {total/100:.2f} 元"))
        answer = [f"{months[0]} 至 {months[-1]} 合计，" + "，".join(lines) + "。"]
        if "net" in values:
            net = values["net"]
            high, low = max(net.values()), min(net.values())
            for label, amount in [("最高", high), ("最低", low)]:
                for m in months:
                    if net[m] == amount:
                        detail = [f"{FIELDS[k][0]} {v[m]} 单" if k == "orders" else
                                  f"{FIELDS[k][0]} {v[m]/100:.2f} 元" for k,v in values.items()]
                        answer.append(f"{label}月 {m}，" + "，".join(detail) + "。")
            a, b = max(net, key=net.get), min(net, key=net.get)
            if high != low and "refunds" in values:
                refunds = values["refunds"][a]-values["refunds"][b]
                answer.append(f"最高月比最低月净额多 {(high-low)/100:.2f} 元，实付差额 {(high-low+refunds)/100:+.2f} 元，退款对净额差异的贡献 {-refunds/100:+.2f} 元。")
            if high != low and "orders" in values:
                answer.append(f"两月订单数相差 {values['orders'][a]-values['orders'][b]:+d} 单。仅凭交易记录无法判断订单量变化的原因。")
        return "\n".join(answer)
