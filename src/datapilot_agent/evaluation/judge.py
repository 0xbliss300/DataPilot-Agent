"""判分只能在 Agent 完成后执行。比较业务行、顺序及类型，不依赖模型自评。"""
import json


def matches(data, turn, path):
    if data is None:
        return False
    if "expected" in turn:
        expected = turn["expected"]
    else:
        from .oracle import expected_rows
        expected = expected_rows(path, turn)
    # JSON 比较同时区别整数、浮点、NULL 与字符串。
    return json.dumps(data.rows) == json.dumps(expected) and len(data.columns) == len(turn["columns"])


def replay(sql, turn, snapshots):
    """相同最终候选只读回放，不允许重新生成。"""
    from ..resource.sqlite_db import SQLiteResource
    scores = {}
    for name in turn.get("snapshots", []):
        path = snapshots[name]
        try:
            data = SQLiteResource(path, dataset="commerce").execute(sql) if sql else None
        except (ValueError, RuntimeError, TimeoutError):
            data = None
        scores[name] = matches(data, turn, path)
    return scores


def display_matches(turn, state, raw, reply):
    """核对窗口、指标、排行和已渲染的每一行，避免正确 SQL 被错误展示。"""
    from datetime import date, timedelta
    from .oracle import displayed_values
    s, data = state.business_state, state.display_result
    if not s or not data or not state.evidence_verified:
        return False
    start = date.fromisoformat(turn["start"])
    if turn["group"]=="trend":
        start = (start+timedelta(days=32)).replace(day=1)
    if (s.metric,s.commerce_group,s.top,s.target.start,str(s.target.end)) != (
            turn["metric"],turn["group"],turn["top"],start,turn["end"]):
        return False
    if str(start) not in reply or str(s.target.end-timedelta(days=1)) not in reply:
        return False
    if not all("| " + " | ".join(str(x) for x in row) + " |" in reply for row in data.rows):
        return False
    header = "| " + " | ".join(data.columns) + " |"
    if header not in reply or ("分" in turn["units"] and "元" not in header):
        return False
    return displayed_values(turn,raw.rows)==list(data.rows)
