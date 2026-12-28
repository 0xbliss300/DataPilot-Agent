"""只读离线查询。所有展示字段取自重新清洗后的事件，不透传日志原文。"""
from collections import Counter, defaultdict
import json
from math import ceil
from pathlib import Path

from .records import sanitize_span
from .summary import build_summary, sum_resources, verification_decisions
from .status import ERROR_CODES, TraceStage, TraceStatus


def read_traces(paths):
    """合并指定 JSONL，按结束时间从新到旧返回完整根及其事件。旧格式保留文件顺序。"""
    grouped = defaultdict(dict)
    # 老数据没有 UTC，跨文件以修改时间近似。坏行、截断和没有根的链不纳入分母。
    for path in sorted((Path(p) for p in paths), key=lambda p: p.stat().st_mtime if p.is_file() else 0):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            for line in stream:
                try:
                    raw = json.loads(line)
                    if not isinstance(raw, dict):
                        continue
                    row = sanitize_span(raw)
                except (ValueError, TypeError, RecursionError, OverflowError):
                    continue
                if not all(row.get(k) for k in ("trace_id", "span_id", "stage")):
                    continue
                if raw.get("parent_span_id") is not None and not row.get("parent_span_id"):
                    continue
                grouped[row["trace_id"]][row["span_id"]] = row
    traces = []
    for group in grouped.values():
        spans = list(group.values())
        roots = [r for r in spans if not r.get("parent_span_id")]
        if len(roots) != 1 or not roots[0].get("status"):
            continue
        # 一个节点恰有一个父指针。若从根无法遍历全部节点，则有孤儿或独立环。
        children = defaultdict(list)
        for row in spans:
            children[row.get("parent_span_id")].append(row["span_id"])
        pending = [roots[0]["span_id"]]
        reached = 0
        while pending:
            reached += 1
            pending.extend(children.pop(pending.pop(), []))
        if reached == len(spans):
            traces.append((build_summary(spans), spans))
    return sorted(reversed(traces), key=lambda t: t[0]["ended_at"] or "", reverse=True)


def format_tree(spans):
    """按父子关系和开始偏移渲染文本树，循环引用和孤立事件不会无限展开。"""
    children = defaultdict(list)
    for row in spans:
        children[row.get("parent_span_id")].append(row)
    lines = []
    keys = ("status", "start_offset_ms", "end_offset_ms", "elapsed_ms", "self_ms", "stage_timeout_ms",
            "budget_remaining_before_ms", "budget_remaining_after_ms", "queue_ms", "attempt",
            "candidate_id", "previous_candidate_id", "snapshot_index", "snapshot", "selected",
            "provider", "model_version", "prompt_version", "model_verified", "input_tokens",
            "output_tokens", "executed", "risk", "risk_threshold", "tags", "strategy", "triggered",
            "verdict", "error_code", "validation_stage", "semantic_status", "evidence", "semantic_risks", "revised_unverified", "reason", "revision_reason", "rule",
            "monthly_source", "warning_codes")
    stack = [(root, 0) for root in children.pop(None, [])]
    while stack:
        row, depth = stack.pop()
        details = " ".join(f"{key}={json.dumps(row[key])}" for key in keys if key in row and
                           (row[key] is not None or key in ("input_tokens", "output_tokens")))
        lines.append("  " * depth + row["stage"] + " " + details)
        siblings = sorted(children.pop(row["span_id"], []), key=lambda r: r.get("start_offset_ms") or 0)
        stack.extend((child, depth + 1) for child in reversed(siblings))
    return "\n".join(lines)


def _distribution(values):
    ordered = sorted(value for value in values if value is not None)
    count = len(ordered)
    return dict(samples=count, total=round(sum(ordered), 3) if count else None, mean=round(sum(ordered) / count, 3) if count else None,
                p50=ordered[ceil(count * .50) - 1] if count else None,
                p95=ordered[ceil(count * .95) - 1] if count else None)


def statistics(summaries):
    """按根请求统计，耗时单位毫秒，分位数取最近秩。缺失用量时保留已知量。"""
    keys = ("total_model_calls", "main_model_calls", "sql_model_calls", "replan_model_calls",
            "sql_calls", "probe_calls", "cache_hits", "retry_count", "usage_reported_calls",
            "known_input_tokens", "known_output_tokens", "verification_triggered",
            "verification_completed", "verification_triggered_count", "verification_completed_count",
            "verification_error_count", "verification_skipped_count", "verification_pass_count",
            "verification_not_applicable_count", "revision_triggered", "counterexample_count",
            "revised_unverified", "warning")
    result = {key: sum(s[key] for s in summaries) for key in keys}
    result["requests"] = len(summaries)
    result["resources"] = sum_resources(s.get("resources", {}) for s in summaries)
    result["warning_codes"] = dict(Counter(code for s in summaries for code in s["warning_codes"]))
    for key in ("status", "strategy"):
        result[key] = dict(Counter(s[key] or "unknown" for s in summaries))
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        values = [s[key] for s in summaries]
        result[key] = sum(values) if None not in values else None
    result["token_usage_complete"] = result["total_tokens"] is not None
    for key in ("end_to_end_ms", "queue_ms", "model_elapsed_ms", "sql_elapsed_ms", "probe_elapsed_ms"):
        result[key] = _distribution([s[key] for s in summaries])
    return result


def _fmt_ms(value):
    """格式化毫秒耗时，缺失时返回占位符。"""
    if value is None:
        return "-"
    return f"{round(value, 3):g}ms"


def _fmt_tokens(summary):
    """格式化 Token 汇总，用量不完整时显式标注，避免误导为总量。"""
    if summary.get("total_tokens") is not None:
        return str(summary["total_tokens"])
    known = (summary.get("known_input_tokens") or 0) + (summary.get("known_output_tokens") or 0)
    if summary.get("usage_reported_calls"):
        return f"{known}*(incomplete)"
    return "N/A"


def _format_span_inline(row):
    """提取单个已清洗 Span 的关键诊断字段，拼装为终端单行摘要。"""
    parts = []
    if row.get("elapsed_ms") is not None:
        parts.append(_fmt_ms(row["elapsed_ms"]))
    if row.get("self_ms") is not None:
        parts.append(f"self={_fmt_ms(row['self_ms'])}")
    if row.get("status"):
        parts.append(f"status={row['status']}")
    if row.get("error_code"):
        parts.append(f"error={row['error_code']}")
    if row.get("warning_codes"):
        parts.append(f"warn={','.join(row['warning_codes'])}")
    if row.get("attempt") is not None:
        parts.append(f"attempt={row['attempt']}")
    if row.get("candidate_id") is not None:
        cand = str(row["candidate_id"])
        if row.get("previous_candidate_id") is not None:
            cand = f"{row['previous_candidate_id']}->{cand}"
        parts.append(f"cand={cand}")
    if row.get("snapshot") is not None:
        parts.append(f"snapshot={row['snapshot']}")
    elif row.get("snapshot_index") is not None:
        parts.append(f"snapshot={row['snapshot_index']}")
    if row.get("selected") is not None:
        parts.append(f"selected={row['selected']}")
    if row.get("strategy") is not None:
        parts.append(f"strategy={row['strategy']}")
    if row.get("triggered") is not None:
        parts.append(f"triggered={row['triggered']}")
    if row.get("risk") is not None:
        risk_str = f"{row['risk']:g}" if isinstance(row["risk"], (int, float)) else str(row["risk"])
        if row.get("risk_threshold") is not None:
            thr = row["risk_threshold"]
            thr_str = f"{thr:g}" if isinstance(thr, (int, float)) else str(thr)
            risk_str = f"{risk_str}/{thr_str}"
        parts.append(f"risk={risk_str}")
    if row.get("tags"):
        parts.append(f"tags={','.join(row['tags'])}")
    if row.get("verdict") is not None:
        parts.append(f"verdict={row['verdict']}")
    if row.get("revised_unverified") is True:
        parts.append("revised_unverified=true")
    if row.get("executed") is False:
        parts.append("executed=false")
    if row.get("queue_ms") is not None:
        parts.append(f"queue={_fmt_ms(row['queue_ms'])}")
    if row.get("stage_timeout_ms") is not None:
        parts.append(f"timeout={_fmt_ms(row['stage_timeout_ms'])}")
    if row.get("budget_remaining_before_ms") is not None or row.get("budget_remaining_after_ms") is not None:
        before = _fmt_ms(row.get("budget_remaining_before_ms"))
        after = _fmt_ms(row.get("budget_remaining_after_ms"))
        parts.append(f"budget={before}->{after}")
    if "input_tokens" in row or "output_tokens" in row:
        inp = row.get("input_tokens")
        out = row.get("output_tokens")
        parts.append(f"tokens={inp if inp is not None else '?'}/{out if out is not None else '?'}")
    if row.get("model_version"):
        parts.append(f"model={row['model_version']}")
    elif row.get("provider"):
        parts.append(f"provider={row['provider']}")
    if row.get("reason"):
        parts.append(f"reason={row['reason']}")
    if row.get("revision_reason"):
        parts.append(f"rev_reason={row['revision_reason']}")
    return f"{row['stage']}  " + "  ".join(parts) if parts else row["stage"]


def format_list_table(summaries):
    """将脱敏后的链路摘要列表渲染为对齐的纯文本表格。"""
    if not summaries:
        return "暂无可展示的追踪记录。"
    headers = ("Trace ID", "Status", "ModelCalls", "SQL", "Probe", "Tokens", "Time")
    rows = [
        (
            str(s.get("trace_id") or "-"),
            str(s.get("status") or "unknown") + ("!" if s.get("warning") else ""),
            str(s.get("total_model_calls", 0)),
            str(s.get("sql_calls", 0)),
            str(s.get("probe_calls", 0)),
            _fmt_tokens(s),
            _fmt_ms(s.get("end_to_end_ms")),
        )
        for s in summaries
    ]
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) for i in range(len(headers))]
    align_right = {2, 3, 4, 5, 6}

    def fmt_row(cols):
        cells = [
            cols[i].rjust(widths[i]) if i in align_right else cols[i].ljust(widths[i])
            for i in range(len(headers))
        ]
        return "  ".join(cells)

    sep = "  ".join("-" * w for w in widths)
    return "\n".join([fmt_row(headers), sep, *(fmt_row(r) for r in rows)])


def format_show_report(summary, spans):
    """渲染单条调用链的终端排查报告，包含概览、树形执行轨迹与验证小节。"""
    status_line = summary.get("status") or "unknown"
    if summary.get("warning_codes"):
        status_line += f" (warnings: {', '.join(summary['warning_codes'])})"
    if summary.get("token_usage_complete"):
        tokens_line = (
            f"{summary.get('total_tokens')} "
            f"(in={summary.get('input_tokens')}, out={summary.get('output_tokens')}, 完整)"
        )
    else:
        tokens_line = (
            f"不完整 (已上报 {summary.get('usage_reported_calls', 0)}/"
            f"{summary.get('total_model_calls', 0)} 次, "
            f"已知 in={summary.get('known_input_tokens', 0)}, out={summary.get('known_output_tokens', 0)})"
        )
    lines = [
        "DataPilot-Agent Trace",
        f"  Trace ID    : {summary.get('trace_id') or '-'}",
        f"  Conv ID     : {summary.get('conv_id') or '-'}",
        f"  Status      : {status_line}",
        f"  Stop Reason : {summary.get('stop_reason') or '-'}",
        f"  Strategy    : {summary.get('strategy') or '-'}",
        f"  Total Time  : {_fmt_ms(summary.get('end_to_end_ms'))}",
        f"  Tokens      : {tokens_line}",
        "",
        "Execution Tree",
    ]
    # 使用父子映射并弹出已访问子节点，避免环或孤立节点导致无限展开。
    children = defaultdict(list)
    for row in spans:
        children[row.get("parent_span_id")].append(row)
    roots = children.pop(None, [])
    visited = set()

    def render_node(node, prefix, is_last, is_root=False):
        span_id = node.get("span_id")
        if span_id in visited:
            return
        visited.add(span_id)
        connector = "" if is_root else ("└── " if is_last else "├── ")
        lines.append(f"{prefix}{connector}{_format_span_inline(node)}")
        next_prefix = "" if is_root else (prefix + ("    " if is_last else "│   "))
        kids = sorted(children.pop(span_id, []), key=lambda r: r.get("start_offset_ms") or 0)
        for idx, child in enumerate(kids):
            render_node(child, next_prefix, idx == len(kids) - 1, is_root=False)

    for root in roots:
        render_node(root, "", True, is_root=True)

    # 验证小节：仅在链路中存在风控/复查相关字段或阶段时展示。
    verify_spans = [
        r for r in spans
        if r.get("stage") in (TraceStage.POLICY_DECIDE, TraceStage.VERIFY_DECISION,
                              TraceStage.VERIFY, TraceStage.PROBE_EXECUTE)
        or r.get("verdict") is not None
        or r.get("risk") is not None
        or r.get("tags")
    ]
    if (
        verify_spans
        or summary.get("verification_triggered")
        or summary.get("verification_completed")
        or summary.get("revised_unverified")
    ):
        decisions = verification_decisions(spans)
        risk_spans = [r["risk"] for r in spans if r.get("stage") == TraceStage.RISK_SCORE and r.get("risk") is not None]
        if not risk_spans:
            risk_spans = [r["risk"] for r in decisions if r.get("risk") is not None]
        if not risk_spans:
            risk_spans = [r["risk"] for r in spans if r.get("risk") is not None]
        risk_scores = list(dict.fromkeys(risk_spans))
        risk_tags = sorted({tag for r in spans for tag in (r.get("tags") or ())})
        verdicts = [r["verdict"] for r in decisions if r.get("verdict")]
        reasons = [
            str(r[k])
            for r in verify_spans
            for k in ("reason", "revision_reason")
            if r.get(k)
        ]
        # 从 Span 的 candidate_id 变化或 summary 汇总判定是否发生修订 SQL。
        sql_execs = [
            r for r in spans if r.get("stage") in (TraceStage.LLM_GENERATE, TraceStage.SQL_EXECUTE)
            and r.get("candidate_id") is not None
        ]
        cand_ids = [r["candidate_id"] for r in sql_execs]
        revised_flag = bool(summary.get("revision_triggered") or any(r.get("previous_candidate_id") is not None for r in spans))
        revised_text = "No"
        if revised_flag:
            revised_text = "Yes"
            if len(set(cand_ids)) > 1:
                revised_text += f" (candidates: {', '.join(str(c) for c in dict.fromkeys(cand_ids))})"
        # 明确区分是否对修订后的 SQL 再次执行了复查。
        if summary.get("revised_unverified"):
            reverify_text = "Not performed (revised_unverified)"
        elif len(decisions) > 1:
            reverify_text = f"Performed ({len(decisions)} decisions)"
        elif revised_flag:
            reverify_text = "Not performed"
        else:
            reverify_text = "Not applicable"
        lines.extend([
            "",
            "Verification",
            f"  Risk Score     : {', '.join(f'{v:g}' if isinstance(v, (int, float)) else str(v) for v in risk_scores) if risk_scores else '-'}",
            f"  Risk Tags      : {', '.join(risk_tags) if risk_tags else '-'}",
            f"  Verdict        : {', '.join(verdicts) if verdicts else '-'}",
            f"  Reason         : {'; '.join(dict.fromkeys(reasons)) if reasons else '-'}",
            f"  Revised SQL    : {revised_text}",
            f"  Reverification : {reverify_text}",
        ])
    return "\n".join(lines)


def format_stats_report(stats):
    """将聚合统计字典渲染为终端可读的性能与成本摘要。"""
    status_dist = ", ".join(f"{k}={v}" for k, v in sorted((stats.get("status") or {}).items())) or "-"
    e2e = stats.get("end_to_end_ms") or {}
    if stats.get("token_usage_complete"):
        tokens_text = (
            f"{stats.get('total_tokens')} "
            f"(in={stats.get('input_tokens')}, out={stats.get('output_tokens')}, 完整)"
        )
    else:
        tokens_text = (
            f"不完整 (已知 in={stats.get('known_input_tokens', 0)}, "
            f"out={stats.get('known_output_tokens', 0)}, "
            f"已上报 {stats.get('usage_reported_calls', 0)}/{stats.get('total_model_calls', 0)} 次)"
        )
    lines = [
        "DataPilot-Agent Trace Stats",
        f"  Requests       : {stats.get('requests', 0)}",
        f"  Status         : {status_dist}",
        "  Latency (ms)   : "
        f"Average={_fmt_ms(e2e.get('mean'))}  "
        f"P50={_fmt_ms(e2e.get('p50'))}  "
        f"P95={_fmt_ms(e2e.get('p95'))} "
        f"(samples={e2e.get('samples', 0)})",
        "  Calls          : "
        f"Model={stats.get('total_model_calls', 0)} "
        f"(main={stats.get('main_model_calls', 0)}, replan={stats.get('replan_model_calls', 0)}, sql={stats.get('sql_model_calls', 0)})  "
        f"SQL={stats.get('sql_calls', 0)}  "
        f"Probe={stats.get('probe_calls', 0)}  "
        f"Cache={stats.get('cache_hits', 0)}",
        f"  Tokens         : {tokens_text}",
        "  Verification   : "
        f"Triggered={stats.get('verification_triggered_count', 0)}  "
        f"Completed={stats.get('verification_completed_count', 0)}  "
        f"Counterexamples={stats.get('counterexample_count', 0)}",
    ]
    return "\n".join(lines)


def format_errors_report(report):
    """按 terminal / warning / recovered 分类渲染错误码分布与异常链路概览。"""
    dist = report.get("traces_by_error_code") or {}
    traces = report.get("traces") or []
    lines = ["DataPilot-Agent Error Report"]
    if not traces:
        lines.append("  未发现异常或带警告的追踪记录。")
        return "\n".join(lines)
    for category in ("terminal", "warning", "recovered"):
        cat_traces = [t for t in traces if t.get("outcome") == category]
        code_counts = dist.get(category) or {}
        if not cat_traces and not code_counts:
            continue
        counts_str = ", ".join(f"{k}={v}" for k, v in sorted(code_counts.items())) or "-"
        lines.append(f"\n[{category}] ({len(cat_traces)} traces)  codes: {counts_str}")
        for item in cat_traces:
            codes = ",".join(item.get("error_codes") or ()) or "-"
            warns = ",".join(item.get("warning_codes") or ()) or "-"
            stages = ",".join(item.get("stages") or ()) or "-"
            lines.append(
                f"  - {item.get('trace_id')}  status={item.get('status')}  "
                f"stop={item.get('stop_reason') or '-'}  "
                f"errors={codes}  warnings={warns}  stages={stages}"
            )
    return "\n".join(lines)


def error_report(traces):
    """每条异常链显示一次，按根终态区分最终失败、成功带警告和恢复。"""
    distribution = defaultdict(Counter)
    reports = []
    for summary, rows in traces:
        failed = summary["status"] in (TraceStatus.FAILED, TraceStatus.DENIED)
        issues = [
            r for r in rows if r.get("status") in (TraceStatus.FAILED, TraceStatus.DENIED, TraceStatus.RETRY)
            or r.get("error_code") in ERROR_CODES
        ]
        if not (failed or issues or summary["warning"]):
            continue
        outcome = "terminal" if failed else "warning" if summary["warning"] else "recovered"
        # 同一异常可能沿执行、尝试和根传播。每个错误码在一条链上只计一次。
        codes = sorted({r["error_code"] for r in issues if r.get("error_code") in ERROR_CODES})
        distribution[outcome].update(codes)
        reports.append(dict(trace_id=summary["trace_id"], outcome=outcome, status=summary["status"],
                            stop_reason=summary["stop_reason"], warning_codes=summary["warning_codes"],
                            error_codes=codes, stages=sorted({row["stage"] for row in issues})))
    return dict(traces_by_error_code=dict(distribution), traces=reports)
