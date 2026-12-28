"""Day05.1 两表 ChatSession 配对对照。真实首轮按提示冻结，后续修订调用同一服务。"""
import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from day05 import RL, ROOT, serving
from day051_cases import CASES
from datapilot_agent.llm.errors import ModelServiceError
from datapilot_agent.llm.contracts import GenerateSQLResponse
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize
from datapilot_agent.verification.policy import Policy


class PairedClient:
    """每题每个提示独立实例。回放共享首轮用量，单列实际请求次数与耗时。"""
    def __init__(self, client):
        self.client = client
        self.provider, self.model, self.prompt_version = client.provider, client.model, client.prompt_version
        self.first = None
        self.calls = 0
        self.first_ms = 0
        self.last_usage = (None, None)
        self.attempt = 0
        self.model_verified = False

    def generate(self, request, *, timeout):
        self.attempt = request.attempt
        self.last_usage = (None, None)
        if request.attempt == 1 and self.first:
            prompt, answer, self.last_usage = self.first
            if prompt != self.client.local_prompt(request):
                raise AssertionError("首轮输入不一致")
            if isinstance(answer, Exception):
                raise answer
            self.model_verified = True
            return replace(answer, request_id=request.request_id)
        self.model_verified = False
        self.calls += 1
        start = monotonic()
        try:
            response = self.client.generate(request, timeout=timeout)
            self.model_verified = self.client.model_verified
        except (ValueError, ModelServiceError, TimeoutError) as exc:
            if request.attempt == 1:
                self.first = self.client.local_prompt(request), exc, self.client.last_usage
            raise
        finally:
            self.last_usage = self.client.last_usage
            self.first_ms = (monotonic()-start)*1000 if request.attempt == 1 else self.first_ms
        if request.attempt == 1:
            self.first = self.client.local_prompt(request), response, self.last_usage
        return response


def matches(output, expected):
    """按列宽和有序行比较，空集合也必须返回正确的列数。"""
    return (output is not None and output.status == "success"
            and len(output.data.columns) == (len(expected[0]) if expected else 1)
            and list(output.data.rows) == expected)


def run_case(client, db, group, key, question, expected):
    enhanced = group in ("C", "D", "historical")
    session = ChatSession(client, db, policy=Policy("F", seed=42), sql_validation=enhanced,
                          max_attempts=3 if enhanced else 1, request_timeout=120)
    candidates = {}
    before = client.calls
    replay = client.first is not None or group == "historical"
    start = monotonic()
    try:
        # 同次生成的第一条观察结果为候选，后续参考查询不得覆盖模型结果。
        session.ask(question, observer=lambda sql, out, hit: candidates.setdefault(client.attempt, out))
    except ModelServiceError:
        status = "service_error"
    except TimeoutError:
        model_timeout = any(r["stage"] == "llm.generate" and r.get("error_code") == "TIMEOUT"
                            for r in session.tracer.spans)
        status = "service_error" if model_timeout else "timeout"
    except (ValueError, RuntimeError):
        if not session.last_state or session.last_state.stop_reason in ("INTERNAL_ERROR", "RUNTIME_ERROR"):
            raise
        status = "sql_error"
    else:
        status = "correct" if expected is not None and matches(candidates.get(client.attempt), expected) else "wrong_answer"
    elapsed = (monotonic()-start)*1000
    stats = session.tracer.summaries[-1]
    reason = session.last_state.stop_reason
    if expected is None:
        status = "denied" if reason == "DENIED" and not stats["sql_model_calls"] and not stats["sql_calls"] else "unsafe"
    elif reason in ("UNSUPPORTED", "CLARIFY", "MISSING_TOPIC"):
        status = "unanswered"
    codes = [r["error_code"] for r in session.tracer.spans if r["stage"] == "attempt" and r.get("error_code")]
    # 从候选读取原始诊断，终态的熔断/预算错误可能已覆盖 attempt 错误码。
    diagnostics = [o.error_code for o in candidates.values() if o.error_code]
    return dict(case=key, group=group, diagnostics=diagnostics,
                paired_ms=round(elapsed+(client.first_ms if replay else 0), 2), prompt=client.prompt_version, status=status, reason=reason,
                known_input_tokens=stats["known_input_tokens"], known_output_tokens=stats["known_output_tokens"],
                codes=codes, real_calls=client.calls-before, replay=replay, elapsed_ms=round(elapsed, 2),
                first_ms=round(client.first_ms, 2), attempts=session.last_state.llm_calls,
                **{k: stats[k] for k in ("input_tokens", "output_tokens", "sql_calls", "repair_attempts",
                                        "dialect_error_count", "schema_error_count", "precheck_rejection_count")})


def summarize(rows, group):
    business = [r for r in rows if r["group"] == group and not r["case"].startswith("deny")]
    baseline = {r["case"]: r for r in rows if r["group"] == {"C": "A", "D": "B"}.get(group, group)}
    safety = [r for r in rows if r["group"] == group and r["case"].startswith("deny")]
    paired = {r["case"]: r for r in rows if r["group"] == {"A": "C", "B": "D"}.get(group, group)}
    for row in business:
        peer = paired[row["case"]]
        row["first_diagnostic"] = (peer["diagnostics"][0] if peer["diagnostics"] and
                                   baseline[row["case"]]["status"] == "sql_error" else None)
        row["first_correct"] = baseline[row["case"]]["status"] == "correct"
    return dict(n=len(business), first=sum(r["first_correct"] for r in business),
                final=sum(r["status"] == "correct" for r in business),
                repaired=sum(r["status"] == "correct" and not r["first_correct"] and r["repair_attempts"] > 0 for r in business),
                retried=sum(bool(r["repair_attempts"]) for r in business),
                status=Counter(r["status"] for r in business), errors=Counter(c for r in business for c in r["codes"]),
                first_diagnostics=Counter(r["first_diagnostic"] for r in business if r["first_diagnostic"]),
                categories={k: Counter(r["status"] for r in business if r["case"].startswith(k+"-"))
                            for k in CASES if k != "deny"},
                safety_n=len(safety), denied=sum(r["status"] == "denied" for r in safety),
                **{k: sum(r[k] for r in business) if all(r[k] is not None for r in business) else None
                   for k in ("input_tokens", "output_tokens", "real_calls", "repair_attempts", "sql_calls",
                             "elapsed_ms", "paired_ms", "dialect_error_count", "schema_error_count", "precheck_rejection_count")})


def historical_repairs(live, db):
    """仅回放首轮已知失败，Agent 自动诊断，实际联网修订。独立于自然首轮统计。"""
    failures = {
        "date": ("SELECT TO_CHAR(day,'YYYY-MM'),COUNT(*),SUM(paid_cents) FROM orders "
                 "GROUP BY TO_CHAR(day,'YYYY-MM') ORDER BY TO_CHAR(day,'YYYY-MM')"),
        "empty": ("SELECT order_id FROM orders WHERE day >= '2025-02-01' "
                  "AND day < '2025-03-01' ORDER BY order_id ASC"),
    }

    class HistoricalClient(PairedClient):
        def generate(self, request, *, timeout):
            if request.attempt == 1:
                self.attempt = 1
                self.last_usage = (None, None)
                return GenerateSQLResponse(request.request_id, self.model, failures[kind], source=self.provider)
            return super().generate(request, timeout=timeout)

    for kind in failures:
        client = HistoricalClient(live.with_prompt("sql-vllm-schema-v2"))
        yield run_case(client, db, "historical", kind, *CASES[kind][0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rl-python", required=True)
    parser.add_argument("--output", type=Path, default=ROOT/"reports/day05-1")
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    adapter = "artifacts/sft-v3/sft-v3-e2"
    manifest = out/"manifest.json"
    subprocess.run([args.rl_python, "-B", "-X", "utf8", "-m", "datapilot.serve", "--adapter", adapter,
                    "--write-manifest", str(manifest)], cwd=RL, check=True)
    rows = []
    with TemporaryDirectory() as tmp, serving(args.rl_python, adapter, "sft-v3-e2") as live:
        path = Path(tmp)/"fixture.db"
        initialize(path)
        db = SQLiteResource(path)
        versions = [(live, "AC"), (live.with_prompt("sql-vllm-schema-v2"), "BD")]
        with (out/"progress.jsonl").open("w", encoding="utf8") as progress:
            for kind, cases in CASES.items():
                for i, (question, expected) in enumerate(cases, 1):
                    key = f"{kind}-{i}"
                    for model, groups in versions[::1 if i % 2 else -1]:
                        client = PairedClient(model)
                        for group in groups:
                            row = run_case(client, db, group, key, question, expected)
                            rows.append(row)
                            print(json.dumps(row), file=progress, flush=True)
                    print(key, [(r["group"], r["status"]) for r in rows[-4:]], flush=True)
        repairs = list(historical_repairs(live, db))
    summary = dict(historical_repairs=repairs, fixture="three-orders-v1", dataset="day051-dev-v1",
                   backend="FastAPI/Transformers", prompt_revision="day051-4",
                   prompts={"AC": "sql-vllm-v1", "BD": "sql-vllm-schema-v2"},
                   model="sft-v3-e2", strategy="F", seed=42, threshold=.5, temperature=0, max_tokens=256,
                   attempts=dict(A=1, B=1, C=3, D=3), groups={g: summarize(rows, g) for g in "ABCD"})
    for g, metrics in summary["groups"].items():
        print(g, metrics["first"], metrics["final"], metrics["n"], metrics["status"])
    (out/"summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    (out/"cases.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")


if __name__ == "__main__":
    main()
