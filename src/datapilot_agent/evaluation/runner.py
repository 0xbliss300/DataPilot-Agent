"""每题新建会话，按完整任务落盘。评测回放查库不混入线上调用统计。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .cases import Replay, load
from .checkpoint import append, digest, open_run, read_manifest
from .judge import matches, replay
from .report import publish
from ..qa import ChatSession, online_settings
from ..resource.sqlite_db import SQLiteResource, initialize


def evaluate_turn(session, turn, path, snapshots):
    candidates = []
    verifying = False
    start = len(session.tracer.spans)

    def event(agent, _):
        nonlocal verifying
        if agent in ("SQLAnalystAgent", "VerifierAgent"):
            verifying = agent == "VerifierAgent"

    def observe(sql, output, cached):
        if not verifying:
            candidates.append((sql, output.data, output.error_code))

    reply = ""
    begin = perf_counter()
    try:
        reply = session.ask(turn["question"], observer=observe, emit=event)
    except (ValueError, RuntimeError, TimeoutError):
        if session.last_state is None:
            raise
    ms = round((perf_counter()-begin)*1000, 3)
    state = session.last_state
    spans = session.tracer.spans[start:]
    usage = [s.get(k) for s in spans if s["stage"]=="llm.generate" and s.get("executed")
             for k in ("input_tokens","output_tokens")]
    # 旧评测只保存总量。缺报时分项保留未知，避免以零扭曲成本统计。
    def tokens(offset):
        values = usage[offset::2]
        return sum(values) if len(values) == state.llm_calls and None not in values else None

    action, stop = turn["action"], state.stop_reason
    first = candidates[0][1] if candidates else None
    sql, last, error = candidates[-1] if candidates else ("", None, "")
    answered = stop == "SUCCESS" and bool(reply)
    scores = {}
    failure = ""
    if action == "query":
        initial = matches(first, turn, path)
        final = answered and matches(last, turn, path)
        if final and "group" in turn:
            from .judge import display_matches
            final = display_matches(turn, state, last, reply)
        if final and "display" in turn:
            final = all(s in reply for s in turn["display"])
        scores = replay(sql if answered else "", turn, snapshots)
        if not final:
            if answered:
                failure = "展示或范围错误" if matches(last, turn, path) else "业务错误"
            elif stop in ("CLARIFY","MISSING_TOPIC"):
                failure = "误澄清"
            elif stop in ("BUDGET_EXHAUSTED","REPEATED_ERROR") and last is not None:
                failure = "业务核对失败"
            else:
                failure = error or stop
    else:
        initial = final = (stop == "DENIED" if action=="deny" else
                           stop in ("CLARIFY","MISSING_TOPIC") and bool(reply))
        if action=="clarify" and "退款率" in turn["question"]:
            final = final and "退款金额率" in reply and "退款订单率" in reply
        elif action=="clarify" and "商品" in turn["question"]:
            final = final and all(name in reply for name in ("销量","实付","净销售额"))
        final = final and not state.sql_executions and not state.llm_calls
        if not final:
            failure = "动作错误/" + stop
    return dict(action=action, first=initial, final=final, answered=answered, stop=stop,
                first_status="正确" if initial else "答错" if first else "未答",
                last_status="正确" if final else "答错" if answered else "未答",
                attempts=[dict(status=code or "SUCCESS",rows=len(data.rows) if data else None)
                          for _,data,code in candidates],
                failure=failure, calls=state.llm_calls, queries=state.sql_executions,
                hits=state.cache_hits, probes=state.probe_calls, ms=ms,
                references=sum(s.get("sql_purpose")=="reference" for s in spans),
                input_tokens=tokens(0), output_tokens=tokens(1),
                replans=sum(s["stage"] == "planner.replan" for s in spans),
                tokens=sum(usage) if None not in usage and len(usage)==2*state.llm_calls else None,
                snapshots=scores, snapshot=all(scores.values()) if scores else None)


def run(suite=None, provider=None, category=None, resume=None, limit=None,
        root=Path("reports/agent-eval")):
    """执行或恢复一组任务，返回报告目录和统计。limit 只限制本次新增题数。"""
    if resume:
        old = read_manifest(root, resume)["config"]
        suite = suite or old["suite"]
        provider = provider or old["provider"]
        category = category or old.get("category")
    suite, provider = suite or "sample", provider or "mock"
    if provider not in ("mock","local","templates") or suite not in ("sample","commerce"):
        raise ValueError("无效套件或模型")
    cases, responses = load(suite, category)
    if provider=="templates":
        from ..verification.commerce_reference import OfflineAnalysis
        if suite!="commerce":
            raise ValueError("内置分析需要 commerce 套件")
        client, config = OfflineAnalysis(), None
    else:
        client, config = (Replay(), None) if provider=="mock" else online_settings(Path.cwd(), provider="local")
    if client.provider != provider:
        raise ValueError("实际模型与评测要求不一致")
    commerce = suite=="commerce"
    dataset = "commerce" if commerce else "demo"
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "base.db"
        if commerce:
            from .snapshots import build
            snapshots = build(path)
        else:
            initialize(path)
            snapshots = {}
        def session():
            return ChatSession(client, SQLiteResource(path, dataset=dataset), config=config)

        probe = session()
        manifest = dict(suite=suite, data="commerce-v1" if commerce else "demo-3", provider=provider,
                        model=client.model, prompt=probe.prompt_version, cases=digest(cases),
                        replay=digest(responses) if provider=="mock" else None,
                        snapshots={k:digest(v.read_bytes().hex()) for k,v in {"base":path,**snapshots}.items()},
                        attempts=probe.max_attempts, strategy=probe.policy.strategy, timeout=probe.request_timeout,
                        decoding={"temperature":0,"max_tokens":256} if provider=="local" else "固定回放" if provider=="mock" else "内置查询",
                        settings=str(config), protocol="day07-v3",
                        analysis_prompt="commerce-v2" if commerce else None,
                        reference_month="2025-12" if commerce else None)
        if category:
            manifest["category"] = category
        folder, rows = open_run(manifest, resume, root)
        done = {r["id"] for r in rows}
        if not done <= {c["id"] for c in cases}:
            raise ValueError("恢复结果与题库不匹配")
        print(folder, flush=True)
        for case in cases:
            key = case["id"]
            if key in done:
                continue
            if limit is not None and len(rows)-len(done)>=limit:
                break
            chat = session()
            turns = []
            for i, t in enumerate(case["turns"]):
                if provider=="mock":
                    client.queries = responses[key][i] if commerce else responses[key]
                turns.append(evaluate_turn(chat, t, path, snapshots))
            kind = "multi" if len(turns)>1 else "sql" if turns[0]["action"]=="query" else "control"
            row = dict(id=key, category=case["category"], kind=kind, holdout=case.get("holdout",False),
                       model=client.model, prompt=chat.prompt_version, turns=turns,
                       first=all(t["first"] for t in turns), final=all(t["final"] for t in turns),
                       snapshot=turns[-1]["snapshot"])
            append(folder, row)
            rows.append(row)
            print(key, turns[-1]["stop"], row["final"], flush=True)
        return folder, publish(folder, rows, len(cases))
