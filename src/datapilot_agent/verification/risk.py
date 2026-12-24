"""演示库的启发式特征，仅决定复查优先级。"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Risk:
    value: float
    tags: tuple[str, ...]


def score(sql: str) -> Risk:
    """按标签去重，返回 [0,1] 分数和可解释的命中项。"""
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql.lower(), flags=re.S)
    text = " ".join(re.sub(r'["`\[\]]', "", text).split())
    hits = {}
    detail = re.search(r"\bjoin refunds\b|\bfrom refunds\b.*\bjoin orders\b", text)
    aggregate = re.search(r"\bsum\s*\([^)]*\bpaid_cents\b|\bcount\s*\(", text)
    if detail and aggregate:
        hits["refund_fanout"] = 6
    for match in re.finditer(r"\bleft (?:outer )?join (\w+)(?: (?:as )?(\w+))?", text):
        table, alias = match.groups()
        name = table if alias in (None, "on", "using") else alias
        where = re.search(r"\bwhere (.*?)(?: group by| order by| limit|$)", text[match.end():])
        if where and re.search(rf"\b{name}\.\w+\s*(?:[<>=!]|is not null|in\b|like\b)", where[1]):
            hits["nullable_side_filtered"] = 4
    if re.search(r"\bdistinct\b[^)]*\b(?:paid_cents|cents)\b", text):
        hits["distinct_amount"] = 3
    if re.search(r"(?:<=|between\s+'[^']+'\s+and)\s*'\d{4}-\d\d-01'", text):
        hits["inclusive_month_end"] = 2
    return Risk(min(10, sum(hits.values())) / 10, tuple(hits))
