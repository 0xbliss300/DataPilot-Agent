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


def grouped_metrics(rows):
    """按任务类别统计。正确、错答和未答只计算查询轮，澄清与拒绝单独评分。"""
    def group(name, tasks):
        turns = [t for row in tasks for t in row["turns"]]
        queries = [t for t in turns if t["action"] == "query"]
        attempts = [a for t in queries for a in t.get("attempts", ())]
        summary = summarize(tasks)
        rates, cost = summary["rates"], summary["cost"]
        for key in ("input_tokens", "output_tokens", "replans"):
            cost[key] = sum(t[key] for t in turns) if all(t.get(key) is not None for t in turns) else None
        correct = sum(t["final"] for t in queries)
        # 候选成功含缓存复用，实际查库仅看 queries。缓存分母是动作次数。
        lookups = cost["queries"] + cost["hits"]
        return dict(category=name, tasks=len(tasks), passed=sum(t["final"] for t in tasks),
                    turns=len(turns), query_turns=len(queries), correct=correct,
                    wrong=rates["wrong"]["hits"], unanswered=rates["unanswered"]["hits"],
                    candidate_successes=sum(a["status"] == "SUCCESS" for a in attempts), candidates=len(attempts),
                    mean_ms=round(sum(t["ms"] for t in turns)/len(turns), 3) if turns else None,
                    p50_ms=summary["p50_ms"], p95_ms=summary["p95_ms"], **cost,
                    calls_per_turn=round(cost["calls"]/len(turns), 3) if turns else None,
                    calls_per_correct=round(cost["calls"]/correct, 3) if correct else None,
                    hit_rate=round(cost["hits"]/lookups, 5) if lookups else None,
                    rates=rates)

    return [group("all", rows)] + [
        group(c, [r for r in rows if r["category"] == c]) for c in sorted({r["category"] for r in rows})
    ]
