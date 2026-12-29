"""浏览器数值精度与行对应关系检查。"""


def _safe(number):
    return number is None or type(number) is int and abs(number) < 2**53


def valid(chart, table):
    """按协议校验原值、展示值与来源行。缺月允许空索引。"""
    size = len(chart["labels"])
    if not size or len(set(chart["labels"])) != size:
        return False
    pair = chart["type"] in ("percent", "average")
    available = False
    for line in chart["series"]:
        if any(len(line[key]) != size for key in ("raw", "rows", "text")):
            return False
        for row, value, text in zip(line["rows"], line["raw"], line["text"]):
            if row is None:
                if value is not None:
                    return False
                continue
            if text != str(table.rows[row][line["column"]]):
                return False
            if pair:
                if not isinstance(value, tuple) or len(value) != 2 or not all(map(_safe, value)):
                    return False
                available |= value[0] is not None and bool(value[1])
            elif not _safe(value):
                return False
            else:
                available |= value is not None
    return available
