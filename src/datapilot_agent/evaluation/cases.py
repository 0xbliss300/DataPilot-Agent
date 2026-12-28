"""公开三题样例与本地套件。用例和固定响应分文件保存。"""
import json
from pathlib import Path

from ..llm.contracts import GenerateSQLResponse

SAMPLE = [
    dict(id="sample1", category="order", turns=[dict(question="全部订单数", action="query",
         columns=["订单数"], units=["笔"], expected=[[3]])]),
    dict(id="sample2", category="order", turns=[dict(question="全部订单实付合计", action="query",
         columns=["实付"], units=["分"], expected=[[22000]])]),
    dict(id="sample3", category="order", turns=[dict(question="退款总金额", action="query",
         columns=["退款"], units=["分"], expected=[[1500]])]),
]
PLAYBACK = {"sample1": ["SELECT COUNT(*) AS 订单数 FROM orders"],
            "sample2": ["SELECT missing FROM orders", "SELECT SUM(paid_cents) AS 实付 FROM orders"],
            "sample3": ["SELECT COUNT(*) AS 退款 FROM refunds"]}


def load(suite, category=None):
    """读取固定路径的任务和独立模拟响应，拒绝重复题号与空套件。"""
    cases, responses = SAMPLE, PLAYBACK
    if suite == "commerce":
        folder = Path("tests/day07")
        if not (folder / "cases.json").exists():
            raise ValueError("完整题库只在本地开发目录提供，请使用默认样例")
        cases, responses = (json.loads((folder / name).read_text(encoding="utf8"))
                            for name in ("cases.json", "responses.json"))
    selected = [c for c in cases if not category or c["category"] == category]
    if not selected or len({c["id"] for c in selected}) != len(selected):
        raise ValueError("题库为空或题号重复")
    for case in selected:
        if suite=="commerce" and case.get("data")!="commerce-v1":
            raise ValueError("题库数据版本不匹配")
        if not case["turns"] or any(t["action"] not in {"query", "clarify", "deny"} for t in case["turns"]):
            raise ValueError("无效轮次")
        for t in case["turns"]:
            if not isinstance(t["question"],str) or not t["question"].strip():
                raise ValueError("问题不能为空")
            if t["action"]=="query" and (not t["columns"] or len(t["columns"])!=len(t["units"])):
                raise ValueError("输出列与计量单位不匹配")
    return selected, responses


class Replay:
    """模型替身只接收当前轮的预录 SQL，不读取判分数据。"""
    model, provider = "fixed-day07", "mock"

    def generate(self, request):
        if not self.queries:
            raise ValueError("没有更多模拟响应")
        sql = self.queries[min(request.attempt - 1, len(self.queries) - 1)]
        return GenerateSQLResponse(request.request_id, self.model, sql, source=self.provider)
