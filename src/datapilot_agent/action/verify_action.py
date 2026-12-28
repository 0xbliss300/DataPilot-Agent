"""将探针运行状态与候选 SQL 的复查结论分开。"""
from contextlib import nullcontext
import sqlite3

from .base import ActionOutput
from .payloads import VerifyInput
from .results import ReviewDecision
from ..core.context import AgentContext
from ..verification import probe
from ..resource.errors import QueryDenied
from ..core.sql_feedback import semantic_hint
from ..verification.risk import Risk, score


class VerifyAction:
    name = "verify"

    def __init__(self, state, policy, *, span=None, clock=None, resource=None):
        self.resource = resource
        self.state, self.policy = state, policy
        self.span, self.clock = span, clock

    def run(self, context: AgentContext, payload: VerifyInput) -> ActionOutput[ReviewDecision]:
        """输入已执行的候选及缓存结果。只有合成反例可以触发业务修订。"""
        state, policy, span, clock = self.state, self.policy, self.span, self.clock
        request, sql, result, item_id = payload.request, payload.sql, payload.result, payload.item_id

        def trace(stage):
            return span(stage, agent="VerifierAgent") if span else nullcontext({})

        with trace("risk.score") as event:
            spec = state.semantic_spec
            risk = score(sql)
            if spec and state.analysis:
                # 退款分组、边界和指定订单空值容易在小样本上偶然答对。
                sensitive = (spec.metric in ("净销售额", "退款次数", "退款订单数") or
                             spec.order_id is not None or spec.period and spec.period.start.day != 1)
                risk = Risk(max(risk.value, state.analysis.score, .5 if sensitive else 0.), risk.tags)
            event.update(risk=risk.value, tags=risk.tags)
        with trace("policy.decide") as event:
            if spec:
                start, reason = True, None
            else:
                start, reason = probe.applicability(request, result)
            event.update(strategy=policy.strategy, eligible=bool(start), triggered=False,
                         selected=False, risk_threshold=policy.threshold,
                         probe_budget_ratio=policy.ratio, seed=policy.config.seed)
            if not start:
                event["reason"] = reason
                return ActionOutput.success(ReviewDecision("not_applicable", risk))
            # 在扣减批次探针资格前先确认总时间预算未耗尽，避免浪费配额。
            if context is not None:
                context.stage_timeout(context.sql_timeout, now=clock() if clock else None)
            triggered, reason = policy.decide(item_id, risk.value)
            event.update(triggered=triggered, selected=triggered, reason=reason)
            if not triggered:
                return ActionOutput.success(ReviewDecision("skipped", risk))
        try:
            code = probe.check(sql, start, state, span=span, context=context, clock=clock, resource=self.resource,
                               **(dict(spec=spec, analysis=state.analysis) if spec else {}))
        except (TimeoutError, QueryDenied):
            raise
        except (sqlite3.Error, ValueError, OverflowError):
            return ActionOutput.failure(
                "PROBE_ERROR", data=ReviewDecision("error", risk), warning_codes=("PROBE_ERROR",),
            )
        if code in ("pass", "not_applicable"):
            return ActionOutput.success(ReviewDecision(code, risk))
        if spec:
            return ActionOutput.success(ReviewDecision("revise", risk, code, semantic_hint(code)))
        hint = ("请先按订单汇总退款，避免重复累计实付金额" if code == "DUPLICATED_ORDER_AMOUNT"
                else "请核对下单月半开区间，保留无退款订单，每单实付只计一次并扣除全部退款")
        return ActionOutput.success(ReviewDecision("revise", risk, code, hint))
