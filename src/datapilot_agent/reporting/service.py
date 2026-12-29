"""报告序列化和本地落盘。导出器只接收冻结的分析结果。"""
import csv
import html
from io import BytesIO, StringIO
import re
from zipfile import ZIP_DEFLATED, ZipFile

from .builder import LIMIT, SHEETS

MIME = {"md": "text/markdown; charset=utf-8", "csv": "text/csv; charset=utf-8",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "zip": "application/zip"}


def _escape(v):
    text = html.escape(str(v) if v is not None else "", quote=False)
    return re.sub(r"([\\|\x60*_\[\]~])", r"\\\1", text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def markdown(r):
    """生成可独立阅读的 UTF-8 报告，明细按原表列序排列。"""
    def line(row):
        return "| " + " | ".join(map(_escape, row)) + " |"

    lines = ["# " + r.title, _escape(r.question),
             f"生成时间 {r.generated.isoformat(timespec='seconds')} · 数据版本 {_escape(r.version)}"]
    if r.missing:
        lines.append("**" + r.missing + "**")
    lines += ["## 统计范围", *[t.title + " · " + _escape(t.scope) for t in r.tables],
              "## 核心结论与经营事实", *[_escape(f) for f in r.facts]]
    for t in r.tables:
        lines += ["## " + t.title + f" · {len(t.rows)} 行", _escape(t.scope),
                  "\n".join([line(t.columns), line(["---"]*len(t.columns)), *map(line, t.rows)])]
    lines += ["## 可能解释（待确认）", r.advice[0], "## 建议验证动作", r.advice[1],
              "## 指标口径", *[t.title + " · " + _escape(t.definition) for t in r.tables],
              "## 数据限制", LIMIT, "## 证据索引",
              *[f"{t.title} · {len(t.rows)} 行，按表头列名定位，行号从首条数据开始。" for t in r.tables]]
    return "\n\n".join(lines) + "\n"


def _csv(t):
    def safe(v):
        # 数值列中的负号是有效符号，文本维度中的公式前缀需显式转义。
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v

    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(map(safe, t.columns))
    for row, values in zip(t.rows, t.values, strict=True):
        writer.writerow(safe(v) if isinstance(raw, str) else v for v, raw in zip(row, values, strict=True))
    return stream.getvalue().encode("utf-8-sig")


def _files(r):
    for t in r.tables:
        top = f"_Top{t.top}" if t.top else ""
        yield f"步骤{t.step}_{SHEETS[t.group]}{top}_展示范围_{len(t.rows)}行.csv", _csv(t)


def _stem(r):
    return f"DataPilot_{r.title}_{r.generated:%Y%m%d_%H%M%S}" + ("_部分结果" if r.missing else "")


def export(r, fmt):
    """返回安全文件名与字节，多个 CSV 通过 ZIP 一次下载。"""
    stem = _stem(r)
    if fmt == "markdown":
        return stem + ".md", markdown(r).encode()
    if fmt == "xlsx":
        from .excel import workbook
        return stem + ".xlsx", workbook(r)
    if fmt != "csv":
        raise ValueError("未知导出格式")
    if len(r.tables) == 1:
        name, data = next(_files(r))
        return stem + "_" + name, data
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
        for name, data in _files(r):
            archive.writestr(name, data)
    return stem + ".zip", buf.getvalue()


def _unique(folder, name, data=None):
    for i in range(10000):
        path = folder / name
        if i:
            path = path.with_name(f"{path.stem}_{i:02}{path.suffix}")
        try:
            if data is None:
                path.mkdir()
            else:
                with path.open("xb") as f:
                    f.write(data)
            return path
        except FileExistsError:
            continue
    raise FileExistsError("同名导出过多，请更换目录")


def save(report, fmt, folder):
    """CLI 写入指定目录并返回实际路径。同名文件采用原子独占创建。"""
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for kind in (("markdown", "csv", "excel") if fmt == "all" else (fmt,)):
        if kind == "csv" and len(report.tables) > 1:
            child = _unique(folder, _stem(report) + "_CSV")
            paths.extend(_unique(child, name, data) for name, data in _files(report))
        else:
            paths.append(_unique(folder, *export(report, "xlsx" if kind == "excel" else kind)))
    return paths
