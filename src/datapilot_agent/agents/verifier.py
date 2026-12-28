"""汇总受控参考核对与合成探针的业务结论和追踪记录。"""


class VerifierAgent:
    @staticmethod
    def validate(state, sql, result, reference, span, *, probed=False):
        """围绕受控的参考查询记录本轮候选结论，不泄露 SQL 或实际结果。"""
        from ..verification.semantic_validator import validate_semantics

        def compare(statement):
            with span("semantic.reference", agent="VerifierAgent"):
                return reference(statement)

        with span("semantic.validate", agent="VerifierAgent"):
            return validate_semantics(state.semantic_spec, sql, result, state.analysis, compare,
                                      business=state.business_state, probed=probed)

    @staticmethod
    def review(execute, action, payload, state, policy, span):
        """每题仅核查一个候选，修订后不追加复查预算。"""
        with span("verify", agent="VerifierAgent") as event:
            output = execute(action, payload)
            decision = output.data
            event.update(status=output.status.value, strategy=policy.strategy, verdict=decision.verdict,
                         risk=decision.risk.value, tags=decision.risk.tags, probe_calls=state.probe_calls,
                         error_code=output.error_code or decision.code)
            with span("verify.decision", agent="VerifierAgent") as outcome:
                outcome.update(status=output.status.value, verdict=decision.verdict,
                               completed=decision.verdict in ("pass", "revise"),
                               counterexample=decision.verdict == "revise",
                               risk=decision.risk.value, tags=decision.risk.tags,
                               rule=decision.code or "NET_SALES",
                               error_code=output.error_code or (decision.code or None))
            return output

    @staticmethod
    def skipped(span, strategy, reason):
        """记录未复查的原因，不对禁用策略或已耗尽资格的候选再次打分。"""
        with span("verify", agent="VerifierAgent", strategy=strategy, verdict="skipped"):
            with span("policy.decide", agent="VerifierAgent") as event:
                event.update(strategy=strategy, eligible=False, triggered=False, reason=reason)
            with span("verify.decision", agent="VerifierAgent") as event:
                event.update(verdict="skipped", completed=False, counterexample=False, reason=reason)
