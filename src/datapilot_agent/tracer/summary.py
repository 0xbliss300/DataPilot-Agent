"""对单条调用链的已脱敏 Span 作纯内存汇总，在线写入和离线回放共用。"""
from typing import TypedDict
from dataclasses import asdict

from ..resource.stats import BUSINESS_DB, TRACE_RESOURCE_FIELDS, TRACE_RESOURCE_TYPES, ResourceStats
from .records import SCHEMA_VERSION
from .status import TraceStage, TraceStatus


class TraceSummary(TypedDict):
    semantic_validation_count: int
    semantic_mismatch_count: int
    semantic_repair_attempts: int
    semantic_repair_success: bool
    semantic_verified: bool
    semantic_unverified: bool
    semantic_error_codes: list[str]
    reference_sql_calls: int
    semantic_elapsed_ms: float | None
    resources: dict[str, dict]
    schema_version: str
    trace_id: str | None
    conv_id: str | None
    root_request_id: str | None
    started_at: str | None
    ended_at: str | None
    status: str
    stop_reason: str | None
    error_code: str | None
    error_category: str | None
    total_model_calls: int
    main_model_calls: int
    replan_model_calls: int
    sql_model_calls: int
    sql_calls: int
    probe_calls: int
    cache_hits: int
    retry_count: int
    dialect_error_count: int
    schema_error_count: int
    precheck_rejection_count: int
    repair_attempts: int
    repair_success: bool
    first_attempt_success: bool
    final_success: bool
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    known_input_tokens: int
    known_output_tokens: int
    token_usage_complete: bool
    usage_reported_calls: int
    end_to_end_ms: float | None
    queue_ms: float | None
    model_elapsed_ms: float | None
    sql_elapsed_ms: float | None
    probe_elapsed_ms: float | None
    strategy: str | None
    verification_triggered: bool
    verification_triggered_count: int
    verification_completed: bool
    verification_completed_count: int
    verification_error_count: int
    verification_skipped_count: int
    verification_not_applicable_count: int
    verification_pass_count: int
    counterexample_count: int
    revision_triggered: bool
    revised_unverified: bool
    warning: bool
    warning_codes: list[str]


def _elapsed(rows):
    if any(r.get("elapsed_ms") is None for r in rows):
        return None
    return round(sum(r["elapsed_ms"] for r in rows), 3)


def _token(row, key):
    value = row.get(key)
    return value if type(value) is int and value >= 0 else None


def verification_decisions(spans):
    """旧日志只记录 verify 包装层，新日志以决策事件为准。"""
    decisions = [row for row in spans if row.get("stage") == TraceStage.VERIFY_DECISION]
    return decisions or [
        row for row in spans if row.get("stage") == TraceStage.VERIFY and row.get("verdict")
    ]


def sum_resources(resource_counts):
    """合并各组已清洗的资源计数与耗时，返回 Trace 公开资源的累计值。"""
    totals = {}
    for group in resource_counts:
        for name, increments in group.items():
            if name in TRACE_RESOURCE_TYPES:
                totals.setdefault(name, ResourceStats()).add(increments)
    return {name: asdict(total) for name, total in totals.items()}


def _span_resource_counts(spans):
    for row in spans:
        name = row.get("resource_name")
        if name in TRACE_RESOURCE_TYPES:
            yield {name: {field: row.get(span_key)
                          for field, (span_key, _) in TRACE_RESOURCE_FIELDS.items()}}
        # 预检在进入 SQLAction 之前被拒绝，只能由请求记录提供。
        if denied := row.get("sql_precheck_denied"):
            yield {BUSINESS_DB: {"requests": denied, "precheck_denied": denied}}


def build_summary(spans: list[dict]) -> TraceSummary:
    """输入一条链的去重事件，返回毫秒、调用数及使用量。缺根时抛 ValueError。"""
    root = next((r for r in reversed(spans) if not r.get("parent_span_id")), None)
    if root is None:
        raise ValueError("缺少根 Span")

    def calls(stage):
        return [r for r in spans if r.get("stage") == stage
                and r.get("executed") is not False and r.get("status") != TraceStatus.SKIPPED]

    main = calls(TraceStage.MAIN_GENERATE)
    replan = calls(TraceStage.PLANNER_REPLAN)
    sql_model = calls(TraceStage.LLM_GENERATE)
    models = main + replan + sql_model + calls(TraceStage.AGENT_THINKING)
    sql = calls(TraceStage.SQL_EXECUTE)
    probes = calls(TraceStage.PROBE_EXECUTE)
    usage = [(_token(r, "input_tokens"), _token(r, "output_tokens")) for r in models]
    reported = sum(i is not None and o is not None for i, o in usage)
    complete = reported == len(models)
    inputs = sum(i or 0 for i, _ in usage)
    outputs = sum(o or 0 for _, o in usage)

    decisions = verification_decisions(spans)
    verdicts = [r.get("verdict") for r in decisions]
    policies = [r for r in spans if r.get("stage") == TraceStage.POLICY_DECIDE]
    triggered = (sum(r.get("triggered") is True for r in policies) if policies else
                 sum(v in ("pass", "revise", "error") for v in verdicts))
    completed = sum(r.get("completed", r.get("verdict") in ("pass", "revise")) is True
                    for r in decisions)
    counterexamples = sum(r.get("counterexample", r.get("verdict") == "revise") is True
                          for r in decisions)
    # 已决定重试但下一轮预算不足时，没有实际发起新的生成。
    retries = sum((r.get("attempt") or 0) > 1 for r in sql_model)
    strategy = root.get("strategy") or next((r["strategy"] for r in spans if r.get("strategy")), None)
    # 只有旧格式可回退到探针计数器；根计数已含各 SQL 子任务，二者不可相加。
    legacy = root.get("schema_version") != SCHEMA_VERSION
    probe_count = len(probes)
    if legacy and not probes:
        probe_count = root.get("probe_calls") or sum(
            r.get("probe_calls") or 0 for r in spans if r.get("stage") == TraceStage.SQL_REQUEST
        )
    queue_ms = root.get("queue_ms")
    queued = calls(TraceStage.QUEUE_WAIT)
    if queue_ms is None and (not legacy or queued):
        queue_ms = _elapsed(queued)
    warnings = {code for r in spans for code in r.get("warning_codes") or ()}
    if "error" in verdicts:
        warnings.add("PROBE_ERROR")
    if any(r.get("revised_unverified") is True for r in spans):
        warnings.add("REVISED_UNVERIFIED")
    # 只数诊断或执行事件，避免 attempt 和 root 重复计入同一错误。
    checks = calls(TraceStage.SQL_VALIDATE)
    codes = [r.get("error_code") for r in checks + sql]
    success = root.get("stop_reason") == "SUCCESS"
    accepted = [r for r in calls(TraceStage.ATTEMPT) if r.get("status") == "success"
                and not r.get("error_code")]
    semantic = calls(TraceStage.SEMANTIC_DECISION)
    failures = [r for r in semantic if r.get("semantic_status") == "MISMATCH"]
    # 一个请求可有多个 SQL 子任务，按请求和轮次关联，避免其他子任务的成功冒充修复。
    corrected = {(r.get("request_id"), r.get("attempt", 0) + 1) for r in failures}
    repaired = sum((r.get("request_id"), r.get("attempt")) in corrected for r in sql_model)
    final = {}
    for r in semantic:
        key = r.get("request_id")
        if key not in final or r.get("attempt", 0) >= final[key].get("attempt", 0):
            final[key] = r
    verified = success and bool(final) and all(r.get("semantic_status") == "VERIFIED" for r in final.values())
    semantic_stages = {TraceStage.SEMANTIC_ANALYZE, TraceStage.SEMANTIC_RESOLVE,
                       TraceStage.SEMANTIC_VALIDATE, TraceStage.SEMANTIC_DECISION}
    return TraceSummary(
        semantic_validation_count=sum(r.get("semantic_status") != "NOT_APPLICABLE" for r in semantic),
        semantic_mismatch_count=len(failures), semantic_repair_attempts=repaired,
        semantic_repair_success=verified and repaired > 0, semantic_verified=verified,
        semantic_unverified=bool(semantic) and not verified,
        semantic_error_codes=sorted({r["error_code"] for r in semantic if r.get("error_code")}),
        reference_sql_calls=sum(r.get("sql_purpose") == "reference" for r in sql),
        semantic_elapsed_ms=_elapsed([r for r in spans if r.get("stage") in semantic_stages]),
        dialect_error_count=codes.count("DIALECT_MISMATCH"),
        schema_error_count=sum(c in {"UNKNOWN_COLUMN", "COLUMN_TABLE_MISMATCH",
                                     "UNKNOWN_ALIAS", "AMBIGUOUS_COLUMN"} for c in codes),
        precheck_rejection_count=sum(bool(r.get("error_code")) for r in checks),
        repair_attempts=retries, repair_success=success and any(r.get("attempt", 0) > 1 for r in accepted),
        first_attempt_success=success and bool(accepted) and retries == 0,
        final_success=success and bool(accepted),
        resources=sum_resources(_span_resource_counts(spans)),
        schema_version=root.get("schema_version", "1"),
        trace_id=root.get("trace_id"), conv_id=root.get("conv_id"),
        root_request_id=root.get("root_request_id") or root.get("request_id"),
        started_at=root.get("started_at"), ended_at=root.get("ended_at"),
        status=root.get("status", "unknown"), stop_reason=root.get("stop_reason"),
        error_code=root.get("error_code"), error_category=root.get("error_category"),
        total_model_calls=len(models), main_model_calls=len(main), replan_model_calls=len(replan),
        sql_model_calls=len(sql_model), sql_calls=len(sql), probe_calls=probe_count,
        cache_hits=len(calls(TraceStage.SQL_CACHE)), retry_count=retries,
        input_tokens=inputs if all(i is not None for i, _ in usage) else None,
        output_tokens=outputs if all(o is not None for _, o in usage) else None,
        total_tokens=inputs + outputs if complete else None, known_input_tokens=inputs,
        known_output_tokens=outputs, token_usage_complete=complete, usage_reported_calls=reported,
        end_to_end_ms=root.get("elapsed_ms"), queue_ms=queue_ms,
        model_elapsed_ms=_elapsed(models), sql_elapsed_ms=_elapsed(sql), probe_elapsed_ms=None if probe_count and not probes else _elapsed(probes),
        strategy=strategy, verification_triggered=bool(triggered), verification_triggered_count=triggered,
        verification_completed=bool(completed), verification_completed_count=completed,
        verification_error_count=verdicts.count("error"), verification_skipped_count=verdicts.count("skipped"),
        verification_pass_count=verdicts.count("pass"),
        verification_not_applicable_count=verdicts.count("not_applicable"),
        counterexample_count=counterexamples, revision_triggered=bool(retries > 0 or "revise" in verdicts),
        revised_unverified="REVISED_UNVERIFIED" in warnings, warning_codes=sorted(warnings),
        warning=bool(warnings) or any(r.get("warning") is True for r in spans),
    )
