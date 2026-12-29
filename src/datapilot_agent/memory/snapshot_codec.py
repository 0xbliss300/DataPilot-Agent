"""本地存储仅使用 JSON 和固定类型白名单，禁止反序列化任意对象。"""
from dataclasses import asdict, replace
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import re

from .base import MonthTopic
from .types import BusinessState, DateRange, FieldSource
from ..reporting.builder import AnalysisReport, Table
from ..resource.versions import permission_version

_PRIVATE = re.compile(r"token\s*[:=]|api[_ -]?key|bearer\s|sk-[\w-]{6,}|password|secret|密钥|密码|"
                      r"https?://\S+@|-----BEGIN .*PRIVATE KEY|\b(?:select|insert|update|delete|pragma|drop)\b", re.I)


def clean(text):
    """疑似凭据按整段移除，避免保留尾部。"""
    return "（敏感内容已隐藏）" if _PRIVATE.search(text) else text


def _label(*parts):
    # 只在本地数据库中比较，绝不替换请求和追踪使用的进程级标签。
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def identity(session):
    """仅用于 SQLite Web 会话，分别标记数据与授权，路径不落盘。"""
    r = session._resources
    r.require_current()
    snapshot = r.resource.context_snapshot_id(label=_label)
    policy = permission_version(r.policy, r.schema, r.probe, r.tools, r.execution, r.scope, label=_label)
    return snapshot, policy


def _json(obj):
    def convert(value):
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError("不支持的快照字段")
    return json.dumps(obj, default=convert, ensure_ascii=False, allow_nan=False)


def encode_state(state):
    if state is None or isinstance(state, MonthTopic) and clean(state.template) != state.template:
        return "null"
    return _json(asdict(state))


def restore_state(raw, session):
    """仅在持久标识相符后调用，换回当前进程的授权和数据标签。"""
    item = json.loads(raw)
    if not item:
        return None
    snapshot, permission = session._context_versions()
    item["permission_version"] = permission
    if "template" in item:
        return MonthTopic(**item)
    for key in ("target", "baseline"):
        if item[key]:
            item[key] = DateRange(**{k: date.fromisoformat(v) for k, v in item[key].items()})
    item["sources"] = tuple(FieldSource(**s) for s in item["sources"])
    item["ranking"] = tuple(tuple(r) for r in item["ranking"])
    item["product_ids"] = tuple(item["product_ids"])
    if item["snapshot_id"]:
        item["snapshot_id"] = snapshot
    return BusinessState(**item)


def encode_report(report):
    # Decimal 单独标记，文本编号、月份和十进制量纲不能混用。
    raw = asdict(replace(report, question=clean(report.question)))
    for table in raw["tables"]:
        table["values"] = [[{"decimal": str(v)} if isinstance(v, Decimal) else v for v in row]
                           for row in table["values"]]
    return _json(raw)


def decode_report(raw):
    data = json.loads(raw)
    data["generated"] = datetime.fromisoformat(data["generated"])
    data["facts"] = tuple(data["facts"])
    for t in data["tables"]:
        t["columns"] = tuple(t["columns"])
        t["rows"] = tuple(tuple(r) for r in t["rows"])
        t["values"] = tuple(tuple(Decimal(v["decimal"]) if isinstance(v, dict) else v for v in row)
                            for row in t["values"])
    data["tables"] = tuple(Table(**t) for t in data["tables"])
    return AnalysisReport(**data)


def presentation(result, save_reports):
    """只保留展示字段，不保存 SQL、错误详情、运行对象和探针。"""
    keys = ("question", "reply", "reason", "table", "source", "calls", "executions", "cache_hits",
            "elapsed", "retries", "step", "visualization", "session", "main_calls", "verified", "usage", "drill",
            "report_id", "report_title", "report_missing", "report_tables")
    doc = {k: result[k] for k in keys if k in result and (save_reports or not k.startswith("report_"))}
    for key in ("steps", "tools"):
        if key in result:
            doc[key] = [presentation(item, save_reports) for item in result[key]]
    doc["attempts"] = []
    doc["archived"] = True
    if "events" in result:
        doc["events"] = [dict(name=e["name"], seconds=e["seconds"], detail="") for e in result["events"]]
    if "question" in doc:
        doc["question"] = clean(doc["question"])
    if doc.get("reason") not in (None, "SUCCESS", "CLARIFY", "MISSING_TOPIC", "CANCELLED", "UNSUPPORTED"):
        doc["reply"] = doc.get("report_missing") or "该轮未完成，详细错误未保存。"
    else:
        doc["reply"] = clean(doc.get("reply", ""))
    return doc
