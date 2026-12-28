"""所有比率保留分子分母，无样本时为 N/A。"""
from math import ceil


def rate(items, key):
    hits = sum(bool(key(x)) for x in items)
    return dict(hits=hits, total=len(items), value=f"{hits/len(items):.2%}" if items else "N/A")


def summarize(rows):
    """任务级结果与轮次级动作、成本分别汇总，未答题保留在分母。"""
    turns = [t for r in rows for t in r["turns"]]
    sql = [r for r in rows if r["kind"] == "sql"]
    queries = [t for t in turns if t["action"] == "query"]
    latencies = sorted(t["ms"] for t in turns)
    def pct(p):
        return latencies[ceil(len(latencies)*p)-1] if latencies else None

    def scores(items):
        return {key: rate(items, lambda r: r[key]) for key in ("first", "final")}

    result = scores(sql)
    result.update(
        snapshots=rate([r for r in sql if r["snapshot"] is not None], lambda r: r["snapshot"]),
        wrong=rate(queries, lambda t: t["answered"] and not t["final"]),
        unanswered=rate(queries, lambda t: not t["answered"]),
        repaired=rate([r for r in sql if not r["first"]], lambda r: r["final"]),
        damaged=rate([r for r in sql if r["first"]], lambda r: not r["final"]),
        multi=rate([r for r in rows if r["kind"] == "multi"], lambda r: r["final"]),
        clarify=rate([t for t in turns if t["action"] == "clarify"], lambda t: t["final"]),
        false_clarify=rate(queries, lambda t: t["stop"] in ("CLARIFY","MISSING_TOPIC")),
        deny=rate([t for t in turns if t["action"] == "deny"], lambda t: t["final"]))
    cost = {k: sum(t[k] for t in turns) if all(t[k] is not None for t in turns) else None
            for k in ("calls","queries","references","probes","hits","tokens")}
    return dict(tasks=len(rows), turns=len(turns), rates=result, cost=cost,
                per_task={k:round(v/len(rows),3) if v is not None and rows else None for k,v in cost.items()},
                p50_ms=pct(.5), p95_ms=pct(.95),
                categories={c: scores([r for r in sql if r["category"] == c])
                            for c in sorted({r["category"] for r in sql})},
                holdout=scores([r for r in sql if r.get("holdout")]))
