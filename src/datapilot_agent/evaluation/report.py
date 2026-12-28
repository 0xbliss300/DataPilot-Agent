"""写入无凭据、无原始模型文本的本地报告。"""
import json
from .metrics import summarize


def publish(folder, rows, total):
    summary = summarize(rows)
    summary["planned"] = total
    failed = [r for r in rows if not r["final"] or r["snapshot"] is False]
    (folder / "failures.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in failed),
                                           encoding="utf8")
    (folder / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8")
    config = json.loads((folder / "manifest.json").read_text(encoding="utf8"))["config"]
    lines = ["# Agent 评测", "", f"{config['provider']} / {config['model']} / {config['data']}，完成 {len(rows)}/{total} 题。",
             "", "| 指标 | 命中/分母 | 比例 |", "| :--- | :---: | :---: |"]
    labels = "首次正确 最终正确 多快照正确 错答 未答 修复 误修复 多轮完成 正确澄清 误澄清 正确拒绝".split()
    for label, item in zip(labels, summary["rates"].values()):
        lines.append(f"| {label} | {item['hits']}/{item['total']} | {item['value']} |")
    for group, scores in {**summary["categories"], "留出题": summary["holdout"]}.items():
        for name, item in scores.items():
            lines.append(f"| {group} {name} | {item['hits']}/{item['total']} | {item['value']} |")
    lines += ["", f"根请求 P50 / P95 为 {summary['p50_ms']} / {summary['p95_ms']} 毫秒。", "",
              "、".join(f"{key} {n if n is not None else '未知'}" for key,n in summary["cost"].items()),
              "", "每题平均用量", "",
              "、".join(f"{key} {n if n is not None else '未知'}" for key,n in summary["per_task"].items()),
              "", "## 未通过任务", ""]
    lines += [f"- {r['id']} " + "、".join(t["failure"] or "快照不一致" for t in r["turns"]
                                     if not t["final"] or t["snapshot"] is False) for r in failed] or ["无"]
    (folder / "report.md").write_text("\n".join(lines)+"\n", encoding="utf8")
    return summary
