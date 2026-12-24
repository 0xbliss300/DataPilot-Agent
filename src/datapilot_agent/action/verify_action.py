"""将探针运行状态与候选 SQL 的复查结论分开。"""
from dataclasses import dataclass
import sqlite3

from .base import ActionOutput
from ..verification import probe
from ..verification.risk import Risk, score


@dataclass(frozen=True)
class ReviewDecision:
    verdict: str
    risk: Risk
    code: str = ""
    hint: str = ""


class VerifyAction:
    def run(self, request, sql, result, state, policy, item_id, *, context=None, clock=None):
        """输入已执行的候选及缓存结果。只有合成反例可以触发业务修订。"""
        risk = score(sql)
        start = probe.applicable_month(request, result)
        if not start:
            return ActionOutput("success", ReviewDecision("not_applicable", risk))
        # 在扣减批次探针资格前先确认总时间预算未耗尽，避免浪费配额。
        if context is not None:
            context.stage_timeout(context.sql_timeout, now=clock() if clock else None)
        if not policy.claim(item_id, risk.value):
            return ActionOutput("success", ReviewDecision("skipped", risk))
        try:
            code = probe.check(sql, start, state, context=context, clock=clock)
        except (sqlite3.Error, ValueError, OverflowError):
            return ActionOutput("failed", ReviewDecision("error", risk), error_code="PROBE_ERROR")
        if code in ("pass", "not_applicable"):
            return ActionOutput("success", ReviewDecision(code, risk))
        hint = ("请先按订单汇总退款，避免重复累计实付金额" if code == "DUPLICATED_ORDER_AMOUNT"
                else "请核对下单月半开区间，保留无退款订单，每单实付只计一次并扣除全部退款")
        return ActionOutput("success", ReviewDecision("revise", risk, code, hint))
