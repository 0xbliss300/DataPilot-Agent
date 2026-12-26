"""对单条调用链的已脱敏 Span 作纯内存汇总，在线写入和离线回放共用。"""
from typing import TypedDict
from dataclasses import asdict
from ..resource.stats import ResourceStats


class TraceSummary(TypedDict):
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


def build_summary(spans: list[dict]) -> TraceSummary:
    """输入一条链的去重事件，返回毫秒、调用数及使用量。缺根时抛 ValueError。"""
    root = next((r for r in reversed(spans) if not r.get("parent_span_id")), None)
    if root is None:
        raise ValueError("缺少根 Span")

    def calls(stage):
        return [r for r in spans if r.get("stage") == stage
                and r.get("executed") is not False and r.get("status") != "skipped"]

    main = calls("main.generate")
    replan = calls("planner.replan")
    sql_model = calls("llm.generate")
    models = main + replan + sql_model + calls("agent.thinking")
    sql = calls("sql.execute")
    probes = calls("probe.execute")
    usage = [(_token(r, "input_tokens"), _token(r, "output_tokens")) for r in models]
    reported = sum(i is not None and o is not None for i, o in usage)
    complete = reported == len(models)
    inputs = sum(i or 0 for i, _ in usage)
    outputs = sum(o or 0 for _, o in usage)

    # 旧日志只有 verify 包装层。新日志只取决策，避免同一反例计算两次。
    decisions = [r for r in spans if r.get("stage") == "verify.decision"]
    if not decisions:
        decisions = [r for r in spans if r.get("stage") == "verify" and r.get("verdict")]
    verdicts = [r.get("verdict") for r in decisions]
    policies = [r for r in spans if r.get("stage") == "policy.decide"]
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
    legacy = root.get("schema_version") != "2"
    probe_count = len(probes)
    if legacy and not probes:
        probe_count = root.get("probe_calls") or sum(
            r.get("probe_calls") or 0 for r in spans if r.get("stage") == "sql.request"
        )
    queue_ms = root.get("queue_ms")
    if queue_ms is None and (not legacy or calls("queue.wait")):
        queue_ms = _elapsed(calls("queue.wait"))
    warnings = {code for r in spans for code in r.get("warning_codes") or ()}
    if "error" in verdicts:
        warnings.add("PROBE_ERROR")
    if any(r.get("revised_unverified") is True for r in spans):
        warnings.add("REVISED_UNVERIFIED")
    resources = {}
    zero = asdict(ResourceStats())
    for row in spans:
        name = row.get("resource_name")
        if name in ("business_db", "probe_db", "date_tools"):
            counts = resources.setdefault(name, zero.copy())
            for field in zero:
                counts[field] += row.get("resource_" + field) or 0
        # 预检在进入 SQLAction 之前被拒绝，只能由请求记录提供。
        if row.get("sql_precheck_denied"):
            counts = resources.setdefault("business_db", zero.copy())
            for field in ("requests", "precheck_denied"):
                counts[field] += row["sql_precheck_denied"]
    return TraceSummary(
        resources=resources,
        schema_version=root.get("schema_version", "1"),
        trace_id=root.get("trace_id"), conv_id=root.get("conv_id"),
        root_request_id=root.get("root_request_id") or root.get("request_id"),
        started_at=root.get("started_at"), ended_at=root.get("ended_at"),
        status=root.get("status", "unknown"), stop_reason=root.get("stop_reason"),
        error_code=root.get("error_code"), error_category=root.get("error_category"),
        total_model_calls=len(models), main_model_calls=len(main), replan_model_calls=len(replan),
        sql_model_calls=len(sql_model), sql_calls=len(sql), probe_calls=probe_count,
        cache_hits=len(calls("sql.cache")), retry_count=retries,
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
