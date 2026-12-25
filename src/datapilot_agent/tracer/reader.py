"""只读离线查询。所有展示字段取自重新清洗后的事件，不透传日志原文。"""
from collections import Counter, defaultdict
import json
from math import ceil
from pathlib import Path

from .records import sanitize_span
from .summary import build_summary
from .status import ERROR_CODES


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
    keys = ("status", "start_offset_ms", "end_offset_ms", "elapsed_ms", "self_ms", "attempt",
            "candidate_id", "previous_candidate_id", "snapshot_index", "provider", "model_version",
            "prompt_version", "model_verified", "input_tokens", "output_tokens", "executed",
            "risk", "tags", "strategy", "triggered", "verdict", "error_code", "revised_unverified",
            "reason", "revision_reason", "rule", "monthly_source", "warning_codes")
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


def error_report(traces):
    """每条异常链显示一次，按根终态区分最终失败、成功带警告和恢复。"""
    distribution = defaultdict(Counter)
    reports = []
    for summary, rows in traces:
        failed = summary["status"] in ("failed", "denied")
        issues = [r for r in rows if r.get("status") in ("failed", "denied", "retry") or r.get("error_code") in ERROR_CODES]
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
