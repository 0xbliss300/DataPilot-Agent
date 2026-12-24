"""单月合成探针复查与双月当前快照核对。"""
from dataclasses import replace
from ..action.verify_action import VerifyAction


class VerifierAgent:
    def review(self, request, sql, result, state, policy, item_id, span, *, context=None, clock=None):
        """每题仅核查一个候选，修订后不追加复查预算。"""
        with span("verify", agent="VerifierAgent") as event:
            output = VerifyAction().run(
                request, sql, result, state, policy, item_id, context=context, clock=clock
            )
            decision = output.data
            event.update(status=output.status, strategy=policy.strategy, verdict=decision.verdict,
                         risk=decision.risk.value, tags=decision.risk.tags, probe_calls=state.probe_calls,
                         error_code=output.error_code or decision.code)
            return decision

    @staticmethod
    def select_monthly(candidate, reference):
        """逐行比较月份与整数指标，允许顺序和别名不同，保留重复行。"""
        if (candidate is not None and len(candidate.columns) == len(reference.columns)
                and all(isinstance(row[0], str) and all(type(v) is int for v in row[1:])
                        for row in candidate.rows)
                and tuple(sorted(candidate.rows)) == reference.rows):
            return replace(candidate, columns=reference.columns, rows=tuple(sorted(candidate.rows))), "model"
        return reference, "fallback"
