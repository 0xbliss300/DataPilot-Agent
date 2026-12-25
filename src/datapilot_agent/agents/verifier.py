"""单月合成探针复查与双月当前快照核对。"""
from dataclasses import replace
from ..action.verify_action import VerifyAction


class VerifierAgent:
    def review(self, request, sql, result, state, policy, item_id, span, *, context=None, clock=None):
        """每题仅核查一个候选，修订后不追加复查预算。"""
        with span("verify", agent="VerifierAgent") as event:
            output = VerifyAction().run(
                request, sql, result, state, policy, item_id, span=span, context=context, clock=clock
            )
            decision = output.data
            event.update(status=output.status, strategy=policy.strategy, verdict=decision.verdict,
                         risk=decision.risk.value, tags=decision.risk.tags, probe_calls=state.probe_calls,
                         error_code=output.error_code or decision.code)
            with span("verify.decision", agent="VerifierAgent") as outcome:
                outcome.update(status=output.status, verdict=decision.verdict,
                               completed=decision.verdict in ("pass", "revise"),
                               counterexample=decision.verdict == "revise",
                               risk=decision.risk.value, tags=decision.risk.tags,
                               rule=decision.code or "NET_SALES",
                               error_code=output.error_code or (decision.code or None))
            return decision

    @staticmethod
    def skipped(span, strategy, reason):
        """记录未复查的原因，不对禁用策略或已耗尽资格的候选再次打分。"""
        with span("verify", agent="VerifierAgent", strategy=strategy, verdict="skipped"):
            with span("policy.decide", agent="VerifierAgent") as event:
                event.update(strategy=strategy, eligible=False, triggered=False, reason=reason)
            with span("verify.decision", agent="VerifierAgent") as event:
                event.update(verdict="skipped", completed=False, counterexample=False, reason=reason)

    @staticmethod
    def select_monthly(candidate, reference):
        """逐行比较月份与整数指标，允许顺序和别名不同，保留重复行。"""
        if (candidate is not None and len(candidate.columns) == len(reference.columns)
                and all(isinstance(row[0], str) and all(type(v) is int for v in row[1:])
                        for row in candidate.rows)
                and tuple(sorted(candidate.rows)) == reference.rows):
            return replace(candidate, columns=reference.columns, rows=tuple(sorted(candidate.rows))), "model"
        return reference, "fallback"
