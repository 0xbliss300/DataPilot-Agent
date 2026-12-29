"""用快照原值生成本地 Excel 文件。图表只引用可见明细区域。"""
from datetime import date
from io import BytesIO
import re

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .builder import LIMIT, SHEETS

INK, TEAL, PALE, WHITE = "133449", "086960", "E7F5F2", "FFFFFF"


def _sheet(book, name):
    ws = book.create_sheet(name)
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.sheet_properties.tabColor = TEAL
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.freeze_panes = "A2"
    for col in "ABCDEFGH":
        ws.column_dimensions[col].width = 16
    return ws


def _cell(ws, row, col, value, bg=WHITE, fg=INK, size=11, bold=False, align="left"):
    c = ws.cell(row, col)
    if isinstance(value, str):
        c.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        c.data_type = "s"  # 维度、列名和原问题均按纯文本处理，禁止变成公式。
    else:
        c.value = value
    c.font = Font(name="Microsoft YaHei", size=size, bold=bold, color=fg)
    c.fill = PatternFill("solid", fgColor=bg)
    c.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True, indent=1)
    return c


def _band(ws, row, text, bg=PALE, fg=INK, size=11):
    ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=8)
    _cell(ws, row, 1, text, bg, fg, size, size > 11)
    ws.row_dimensions[row].height = max(32, 18 * (1 + len(text)//50), size * 2.4)
    return row + 1


def _format(label):
    if label.endswith(("率", "环比", "占比")):
        return "0.00%;[Red]-0.00%;0.00%"
    if "（元" in label:
        return "#,##0.00;[Red]-#,##0.00;0.00"
    return "#,##0;[Red]-#,##0;0"


def _summary(ws, report):
    _band(ws, 1, "DataPilot   /   " + report.title, INK, WHITE, 19)
    _band(ws, 2, report.generated.isoformat(timespec="seconds") + "     ·     " + report.version, TEAL, WHITE)
    _band(ws, 3, report.question)
    row = 4
    t = report.tables[0]
    if report.missing:
        row = _band(ws, row, report.missing, "FCE9D8")
    if t.group == "trend" and t.rows:
        row = _band(ws, row, f"{t.rows[-1][0]}    /    步骤{t.step} 第{len(t.rows)}行", WHITE, TEAL, 12)
        for col, idx in zip((1, 3, 5, 7), (1, 4, 7, 10)):
            for pos in (row, row+1):
                ws.merge_cells(start_row=pos, end_row=pos, start_column=col, end_column=col+1)
            bg = PALE if col == 5 else "F0F5F9"
            _cell(ws, row, col, t.columns[idx], bg, TEAL, 11, True, "center")
            c = _cell(ws, row+1, col, t.values[-1][idx], bg, INK, 17, True, "center")
            c.number_format = _format(t.columns[idx])
        ws.row_dimensions[row].height = 25
        ws.row_dimensions[row+1].height = 36
        row += 2
    for title, lines in (("经营事实与变化拆解", report.facts), ("可能解释  /  待确认", [report.advice[0]]),
                         ("建议验证动作", [report.advice[1]]), ("统计范围", [t.title+" · "+t.scope for t in report.tables])):
        row = _band(ws, row, title, TEAL, WHITE, 12)
        for i, text in enumerate(lines):
            row = _band(ws, row, text, WHITE if i % 2 == 0 else PALE)


def _chart(ws, t):
    if not t.rows or t.group not in ("trend", "category", "product", "region"):
        return
    trend = t.group == "trend"
    metric = 8 if trend else len(t.columns) - int(t.columns[-1] in ("变化率", "名次"))
    category = 1 if trend or t.group == "region" else 2
    if metric <= category or all(r[metric-1] is None for r in t.values):
        return
    chart = LineChart() if trend else BarChart()
    if not trend:
        chart.type = "bar"
    chart.title, chart.legend = t.columns[metric-1], None
    end = len(t.rows) + 4
    chart.add_data(Reference(ws, min_col=metric, min_row=4, max_row=end), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=category, min_row=5, max_row=end))
    if trend:
        chart.x_axis.numFmt = "yyyy-mm"
        chart.series[0].marker.symbol = "circle"
    chart.series[0].graphicalProperties.solidFill = TEAL
    chart.series[0].graphicalProperties.line.solidFill = TEAL
    chart.width = 19
    ws.add_chart(chart, f"A{end+2}")


def _detail(ws, t):
    _band(ws, 1, t.title, INK, WHITE, 16)
    _band(ws, 2, t.scope)
    _band(ws, 3, f"{len(t.rows)} 行 · {t.definition}", WHITE)
    ws.freeze_panes = "B5"
    ws.print_title_rows = "1:4"
    ws.row_dimensions[4].height = 38
    for col, label in enumerate(t.columns, 1):
        _cell(ws, 4, col, label, TEAL, WHITE, 10, True)
        letter = get_column_letter(col)
        ws.column_dimensions[letter].width = max(18, min(34, 2*len(label)+7))
        if t.rows and any(word in label for word in ("变化", "环比")):
            for op, color in (("lessThan", "B83430"), ("greaterThan", TEAL)):
                ws.conditional_formatting.add(f"{letter}5:{letter}{len(t.rows)+4}",
                    CellIsRule(operator=op, formula=["0"], font=Font(color=color, bold=True)))
    for row, values in enumerate(t.values, 5):
        ws.row_dimensions[row].height = 28
        for col, value in enumerate(values, 1):
            label = t.columns[col-1]
            fmt = _format(label)
            if label == "月份" and re.fullmatch(r"\d{4}-\d{2}", str(value)):
                value, fmt = date.fromisoformat(value + "-01"), "yyyy-mm"
            elif label == "日期" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value)):
                value, fmt = date.fromisoformat(value), "yyyy-mm-dd"
            if label.endswith("编号") and value is not None:
                value = str(value)
            c = _cell(ws, row, col, value, WHITE if row % 2 else PALE,
                      align="left" if isinstance(value, str) else "right")
            if value is None:
                c.comment = Comment(str(t.rows[row-5][col-1] or "空值"), "DataPilot")
            elif not isinstance(value, str):
                c.number_format = fmt
    ws.auto_filter.ref = f"A4:{get_column_letter(len(t.columns))}{len(t.rows)+4}"
    _chart(ws, t)


def workbook(report):
    """返回 XLSX 字节。缺少的基础工作表明确说明原因，不填模拟数据。"""
    book = Workbook()
    book.remove(book.active)
    _summary(_sheet(book, "分析摘要"), report)
    names = ["经营趋势", "品类分析", "商品分析", *[SHEETS[t.group] for t in report.tables]]
    for name in dict.fromkeys(names):
        tables = [t for t in report.tables if SHEETS[t.group] == name]
        if not tables:
            _band(_sheet(book, name), 1, name + " · " + (report.missing or "本轮未涉及"), INK, WHITE, 14)
        for t in tables:
            _detail(_sheet(book, name), t)
    ws = _sheet(book, "口径说明")
    row = _band(ws, 1, "指标定义与来源", INK, WHITE, 16)
    for t in report.tables:
        row = _band(ws, row, t.title + f"    /    {len(t.rows)} 行", TEAL, WHITE, 12)
        row = _band(ws, row, t.definition)
        row = _band(ws, row, t.scope, WHITE)
    _band(ws, row, LIMIT + " 证据行号从首条数据起算。")
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()
