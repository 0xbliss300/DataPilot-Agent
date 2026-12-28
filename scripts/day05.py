"""Day05 本机联调。模型进程使用 RL 环境，业务执行与判分使用 Agent 环境。"""
import argparse
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import httpx

from day05_cases import CASES, question
from datapilot_agent.core.sql_precheck import precheck_sql
from datapilot_agent.llm.contracts import GenerateSQLRequest
from datapilot_agent.llm.errors import ModelServiceError
from datapilot_agent.llm.vllm_client import VLLMClient
from datapilot_agent.qa import ChatSession
from datapilot_agent.resource.schema import SchemaResource
from datapilot_agent.resource.sqlite_db import SQLiteResource, initialize
from datapilot_agent.verification.policy import Policy
from datapilot_agent.verification.probe import applicable_month
from datapilot_agent.verification.risk import score

ROOT = Path(__file__).resolve().parents[1]
RL = ROOT.parent / "DataPilot-RL"
# 仅用于固定的训练模板对照，业务会话仍从授权资源读取两表元数据。
SCHEMA = ["orders(id,day,paid_cents)", "order_items(order_id,product_id,qty)",
          "products(id,category)", "refunds(order_id,cents)"]
RULES = ["order_id 对应 orders.id，product_id 对应 products.id。",
         "日期为北京时间，快照截至 2025-04-30，日期范围包括起始日。",
         "日期按下单日，订单均已支付，金额单位为分。",
         "退款均成功，订单净额为实付减去该订单全部退款，未退款按零扣除。",
         "订单明细每行一种商品，qty 为件数。只列有记录的分组。"]


@contextmanager
def serving(python, adapter, model):
    """仅管理本次启动的回环子进程，退出时释放显存。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen([python, "-B", "-X", "utf8", "-m", "datapilot.serve",
                             "--adapter", adapter, "--port", str(port)], cwd=RL)
    try:
        deadline = monotonic() + 180
        with httpx.Client(trust_env=False, timeout=3) as http:
            while monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("本机模型服务启动失败")
                try:
                    if http.get(url+"/health").json().get("model") != model:
                        raise RuntimeError("模型别名不一致")
                    break
                except httpx.HTTPError:
                    sleep(1)
            else:
                raise TimeoutError("服务未就绪")
        yield VLLMClient(model, url+"/v1")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=30)


def execute(db, sql):
    try:
        precheck_sql(sql)
        result = db.execute(sql)
        return result
    except (ValueError, TimeoutError):
        return None


def parity(client, db, refs):
    """先验证全部输入。双方执行失败不算执行结果一致。"""
    inputs = [GenerateSQLRequest(key, client.model, "sqlite", question(key, q), SCHEMA, RULES)
              for key, q, _ in CASES]
    if len(inputs) != len(refs) or any(client.local_prompt(req) != ref["prompt"]
                                      for req, ref in zip(inputs, refs)):
        raise ValueError("提示不一致，停止对照")
    for req, ref, (_, _, expected) in zip(inputs, refs, CASES):
        row = dict(case=req.request_id, model=client.model, prompt_version="d2-v1",
                   prompt_match=True, offline_tokens=ref["tokens"], offline_stop=ref["finish"])
        start = monotonic()
        try:
            sql = client.generate(req, timeout=60).sql
        except (ModelServiceError, TimeoutError, ValueError) as exc:
            row.update(status="service_error", error=getattr(exc, "code", type(exc).__name__))
        else:
            a = execute(db, ref["raw"]) if ref["finish"] == "stop" else None
            b = execute(db, sql)
            row.update(online_tokens=client.last_usage[0], online_stop="stop",
                       token_match=ref["tokens"] == client.last_usage[0],
                       sql_match=ref["raw"].strip() == sql, offline_executable=a is not None,
                       online_executable=b is not None,
                       result_match=a is not None and b is not None and a.rows == b.rows,
                       status="sql_error" if b is None else "correct" if list(b.rows) == expected else "wrong_answer")
        row["elapsed_ms"] = round((monotonic()-start)*1000)
        print(req.request_id, row["status"], flush=True)
        yield row


class Replay:
    """只冻结第一条 SQL。修订请求仍调用真实服务，避免使用答案指导生成。"""
    def __init__(self, client, first):
        self.client, self.first = client, first
        self.provider, self.model = client.provider, client.model
        self.prompt_version = client.prompt_version

    def generate(self, request, *, timeout):
        if request.attempt == 1:
            return replace(self.first, request_id=request.request_id)
        return self.client.generate(request, timeout=timeout)


def study(client, db):
    schema = SchemaResource()
    frozen, scores, errors = {}, {}, {}
    for i, prefix in enumerate(("", "查询", "统计", "请问")):
        for month, cents in ((3, 13500), (4, 7000)):
            key = f"{i}-{month}"
            q = f"{prefix}2025年{month}月净销售额是多少，单位分"
            req = GenerateSQLRequest(key, client.model, "sqlite", q, schema.tables(), list(schema.rules))
            try:
                first = client.generate(req)
            except (ModelServiceError, TimeoutError, ValueError):
                errors[key] = "service_error"
                continue
            result = execute(db, first.sql)
            if result is not None and applicable_month(req, result):
                scores[key] = score(first.sql).value
            frozen[key] = q, cents, first, result is not None and result.rows == ((cents,),)
    report = dict(samples=8, service_errors=len(errors), eligible=len(scores),
                  first_correct=sum(v[-1] for v in frozen.values()), groups={})
    for group in "FHI":
        policy = Policy.batch(group, scores, ratio=.3, seed=42)
        counts = dict(correct=0, wrong_answer=0, sql_error=0, service_error=len(errors), probes=0, repairs=0)
        for key, (q, cents, first, _) in frozen.items():
            s = ChatSession(Replay(client, first), db, policy=policy, max_attempts=3, request_timeout=120)
            try:
                answer = s.ask(q, item_id=key)
                outcome = "correct" if f"| {cents} |" in answer else "wrong_answer"
            except (ModelServiceError, TimeoutError):
                outcome = "service_error"
            except (ValueError, RuntimeError):
                outcome = "sql_error"
            counts[outcome] += 1
            counts["probes"] += s.last_state.probe_calls
            counts["repairs"] += s.last_state.llm_calls - 1
        counts["reviewed"] = len(policy.used)
        report["groups"][group] = counts
    h, i = (report["groups"][k]["reviewed"] for k in "HI")
    report["equal_budget"] = h == i == int(len(scores)*.3) and h > 0
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rl-python", required=True)
    parser.add_argument("--adapter", default="artifacts/sft-v3/sft-v3-e2")
    parser.add_argument("--output", type=Path, default=ROOT/"reports")
    args = parser.parse_args()
    out = args.output / "serving-v1"
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        source, offline = Path(tmp)/"inputs.json", Path(tmp)/"reference.json"
        source.write_text(json.dumps([dict(question=question(k,q)) for k,q,_ in CASES]), encoding="utf8")
        subprocess.run([args.rl_python, "-B", "-X", "utf8", str(ROOT/"scripts/day05_reference.py"),
                        str(source), str(offline), args.adapter], cwd=RL, check=True)
        ref = json.loads(offline.read_text(encoding="utf8"))
        meta = ref["manifest"]
        dbpath = Path(tmp)/"fixture.db"
        initialize(dbpath)
        db = SQLiteResource(dbpath)
        with serving(args.rl_python, args.adapter, meta["model_version"]) as client:
            rows = list(parity(client, db, ref["rows"]))
            for row in rows:
                row["tokenizer"] = meta["base_model"]+"@"+meta["base_revision"]
            (args.output/"serving-parity.jsonl").write_text(
                "".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
            session = ChatSession(client, db, policy=Policy("I", threshold=0), max_attempts=3, request_timeout=120)
            live = []
            for q, expected in (("2025年3月净销售额是多少，单位分", 13500), ("那4月呢？", 7000)):
                try:
                    reply = session.ask(q)
                    status = "correct" if f"| {expected} |" in reply else "wrong_answer"
                except (RuntimeError, TimeoutError, ValueError):
                    status = session.last_state.stop_reason
                live.append(dict(status=status, calls=session.last_state.llm_calls,
                                 probes=session.last_state.probe_calls, verified=session.last_state.evidence_verified))
            session.tracer.release(Path(tmp)/"trace.jsonl")
            (out/"live-trace.jsonl").write_bytes((Path(tmp)/"trace.jsonl").read_bytes())
            print(live, flush=True)
            meta.update(live=live, study=study(client, db), backend="FastAPI/Transformers",
                        fixture="three-orders-v1", risk_threshold=.5, ratio=.3, seed=42, attempts=3,
                        business_prompt=client.prompt_version)
            (out/"summary.json").write_text(json.dumps(meta, indent=2), encoding="utf8")
            print(meta["study"])


if __name__ == "__main__":
    main()
