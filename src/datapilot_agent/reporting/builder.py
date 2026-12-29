"""仅冻结已发布的表格。快照不持有会话、SQL、模型回复或数据库连接。"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import re
from uuid import uuid4

from ..verification.metrics import COMMERCE_METRICS, METRICS

SHEETS = dict(trend="经营趋势", category="品类分析", category_month="品类分析",
              product="商品分析", region="地区分析", user="用户分析", sales="销售明细")
LIMIT = "仅含本轮已展示行。缺数据或不可计算在工作簿中留空，零值保留。"
HYPOTHESIS = "金额变化只能说明贡献。商品组合或促销节奏可能有影响，退款增加也不能证明商品质量有问题。"
ACTION = "按商品核对销量、成交价与活动日期。若退款增加，继续核对退款原因和商品批次。"


@dataclass(frozen=True)
class Table:
    step: int
    group: str
    scope: str
    definition: str
    columns: tuple
    rows: tuple
    values: tuple
    top: int
    target_month: str = ""

    @property
    def title(self):
        return f"步骤{self.step} · {SHEETS[self.group]}"


@dataclass(frozen=True)
class AnalysisReport:
    id: str
    title: str
    question: str
    generated: datetime
    version: str
    tables: tuple[Table, ...]
    facts: tuple[str, ...]
    missing: str

    @property
    def advice(self):
        groups = {t.group for t in self.tables}
        if groups <= {"user", "region"}:
            return ("用户结构和观察期长度可能影响结果，当前汇总无法区分两者。",
                    "按相同时间窗口分组核对用户数、下单次数和复购间隔。")
        if all(t.columns == ("商品编号", "商品") for t in self.tables):
            return ("未售出可能与上架时间或库存有关。", "先核对在架日期和可售库存，再检查曝光与转化。")
        if any(t.group == "trend" or any("退款" in c or "变化" in c for c in t.columns)
               for t in self.tables):
            return HYPOTHESIS, ACTION
        return ("当前统计范围无法单独判断价格、供给或需求的影响。", "保持筛选条件一致，补充相邻期间的销量和成交价进行核对。")


def _scope(item):
    s = item.display_state
    group = s.commerce_group if s and s.commerce_group else "sales"
    if item.verified_product and group == "sales":
        return "product", "单品 · 全期 · 金额单位为分", "净销售额 · " + COMMERCE_METRICS["net"].formula, 0
    parts = []
    if s and s.target:
        parts.append(f"{s.target.start} 至 {s.target.end-timedelta(days=1)}（下单日）")
        if s.baseline:
            parts.append(f"基期 {s.baseline.month}")
    if group == "sales":
        metric = METRICS.get(s.metric) if s else None
        return group, " · ".join(parts) or "当前查询", metric.hint if metric else "单位见原表", 0
    if s.region or not (s.category_id or s.product_ids):
        parts.append(s.region or "全店")
    if s.category_id:
        parts.append(f"{s.category_name}（编号 {s.category_id}）")
    if s.product_ids:
        parts.append("固定商品 " + "、".join(map(str, s.product_ids)))
    if s.top:
        parts.append(f"Top {s.top} · 仅导出截取范围" + ("，合计行另列" if any(
            len(row) > 1 and row[1] == "其余合计" for row in item.table.rows) else ""))
    if group in ("category", "product") and not s.product_ids and s.metric != "unsold":
        parts.append(("按变化额" if s.comparison == "change" else "按本期值") +
                     ("升序" if s.ordering == "asc" else "降序"))
    meta = COMMERCE_METRICS[s.metric]
    formula = meta.aliases[0] + " · " + meta.formula
    if group == "trend":
        formula = "净额为实付减成功退款，订单去重。环比为变化额除以前一自然月值，退款对净额贡献取变化额的相反数。"
    elif s.baseline:
        formula += "。变化为本期减基期，变化率为变化除以正基期值。"
    return group, " · ".join(parts), formula, s.top


def _columns(item, group):
    """旧两表和单品查询按位置核验，SQL 别名可能误标单位或包含表达式。"""
    original = tuple(item.table.columns)
    if item.verified_product:
        return (METRICS["净销售额"].label,)
    if group != "sales":
        return original
    state = item.display_state
    if item.source and len(original) == 5:
        return ("月份", *(METRICS[k].label for k in ("净销售额", "订单数", "实付金额", "退款金额")))
    if state and state.metric in METRICS:
        dimensions = ("月份",) if item.source else state.dimensions
        return (*dimensions, METRICS[state.metric].label)
    return tuple(f"列{i}" for i in range(1, len(original)+1))


def _typed(item, group):
    """从分、分子和分母换算为工作簿数值，避免从四舍五入的文本反推。"""
    table = item.table
    if not item.display_values:
        return tuple(tuple(r) for r in table.rows)
    width = dict(trend=1, category_month=3, user=0, region=1, product=2, category=2)[group]
    result = []
    for row, raw in zip(table.rows, item.display_values, strict=True):
        values = list(row)
        for col, v in enumerate(raw, width):
            label = table.columns[col]
            if isinstance(v, tuple):
                n, d = v
                scale = 100 if "客单价" in label else 1
                v = Decimal(n) / (d * scale) if d and n is not None else None
            elif v is not None and "（元）" in label:
                v = Decimal(v) / 100
            values[col] = v
        if table.columns[-1] == "名次" and values[-1] == "不可计算":
            values[-1] = None
        result.append(tuple(values))
    return tuple(result)


def _facts(t):
    rows, cols = t.rows, t.columns
    if not rows:
        yield f"{t.title}没有匹配记录。"
    elif t.group == "trend":
        last = rows[-1]
        if len(rows) > 1:
            yield f"{rows[-2][0]} 净额 {rows[-2][7]} 元。[步骤{t.step} 第{len(rows)-1}行，净额列]"
        yield (f"{last[0]} 净额 {last[7]} 元，环比变化 {last[8]} 元（{last[9]}）。"
               f"[步骤{t.step} 第{len(rows)}行，净额及变化列]")
        if len(last) == 14:
            yield (f"实付变化贡献 {last[2]} 元，退款变化贡献 {last[13]} 元。"
                   f"[步骤{t.step} 第{len(rows)}行，实付变化额、退款变化对净额贡献]")
    elif t.group == "sales" and cols[0] in ("月份", "日期"):
        for i, row in enumerate(rows, 1):
            yield f"{row[0]} {cols[1]} {row[1] if row[1] is not None else '缺数据'}。[步骤{t.step} 第{i}行，第2列]"
        if len(rows) == 2:
            before, after = sorted(rows, key=lambda r: r[0] == t.target_month) if t.target_month else sorted(rows)
            if None not in (before[1], after[1]):
                change = f"{after[0]} 较 {before[0]} 的{cols[1]}变化 {after[1]-before[1]}"
                if len(cols) == 5 and None not in (*before[3:], *after[3:]):
                    change += f"，实付贡献 {after[3]-before[3]} 分，退款贡献 {before[4]-after[4]} 分"
                yield f"{change}。[步骤{t.step} 第1至2行，{ '、'.join(cols[1:]) }]"
    elif cols == ("商品编号", "商品"):
        yield f"统计期内有 {len(rows)} 款商品没有已支付明细。[步骤{t.step} 全表]"
    elif len(cols) == 1:
        value = rows[0][0] if rows[0][0] is not None else "缺数据"
        yield f"{cols[0]} {value}。[步骤{t.step} 第1行，{cols[0]}]"
    else:
        index = -2 if cols[-1] in ("变化率", "名次") else -1
        detail = cols[-1] == "变化率" and t.group == "product"
        for i, row in enumerate(rows if detail else rows[:1], 1):
            name = row[1] if t.group in ("category", "product") else row[0] if t.group == "region" else ""
            if t.group == "category_month":
                name = f"{row[0]} {row[2]}"
            value = row[index] if row[index] is not None else "缺数据"
            if cols[-1] == "变化率" and t.group == "category" and "按变化额升序" in t.scope:
                name += "在展示品类中变化额最小，"
            yield f"{name} {cols[index]} {value}。[步骤{t.step} 第{i}行，{cols[index]}]".strip()


def build_report(question, results, reason="SUCCESS"):
    """报告是可选输出。无法对齐来源时保留原始问答，不开放下载。"""
    try:
        return _snapshot(question, results, reason)
    except (IndexError, AttributeError, TypeError, KeyError, ValueError, ArithmeticError):
        return None


def _snapshot(question, results, reason):
    """从本轮工具结果创建不可变报告。没有已核验表格或超出缓存限制时返回 None。"""
    items = [s for r in results for s in (r.steps or (r,))]
    tables, versions, skipped = [], [], []
    cells = size = 0
    for index, item in enumerate(items, 1):
        if item.reason != "SUCCESS" or not item.verified or item.table is None:
            skipped.append(str(index))
            continue
        group, scope, formula, top = _scope(item)
        cols = _columns(item, group)
        state = item.display_state
        target = state.target.month if group == "sales" and state and state.target else ""
        if group == "sales" and len(cols) == 5:
            formula = "净销售额为订单实付减该订单全部退款，金额单位为分，订单按笔计。"
            if not target:
                scope = "下单月 " + "、".join(str(row[0]) for row in item.table.rows)
        rows = tuple(tuple(r) for r in item.table.rows)
        cells += len(cols) * (1 + len(rows))
        if not cols or cells > 20000:
            return None
        size += sum(len(str(v).encode()) for row in (cols, *rows) for v in row)
        if size > 1_000_000 or any(len(r) != len(cols) for r in rows):
            return None
        # 快照与表格必须逐行对齐。没有可靠来源的结果不开放下载。
        if group == "trend" and len(cols) not in (13, 14):
            return None
        if item.display_values and len(item.display_values) != len(rows):
            return None
        tables.append(Table(item.step_id or index, group, scope, formula, cols, rows, _typed(item, group), top, target))
        versions.append(item.dataset)
    if not tables:
        return None
    missing = ""
    if reason != "SUCCESS" or skipped:
        names = ("经营总览", "品类贡献", "商品下钻")[len(tables):] if items[0].step_id else ()
        absent = "、".join(names) or ("步骤" + "、".join(skipped) if skipped else "最终核对")
        missing = f"部分结果 · 缺失{absent}。仅列已核验内容。"
    # 整句隐藏，避免只遮住凭据前缀或把用户粘贴的 SQL 写进文件。
    if re.search(r"(?i)token|secret|password|api.?key|bearer|sk-|密钥|密码|https?://|\b(select|insert|delete|drop|update|pragma)\b", question):
        question = "（已隐藏原问题）"
    title = "经营分析报告" if len(tables) > 1 else SHEETS[tables[0].group] + "报告"
    return AnalysisReport(uuid4().hex, title, question[:1000], datetime.now().astimezone(),
                          "、".join(dict.fromkeys(versions)), tuple(tables),
                          tuple(f for t in tables for f in _facts(t)), missing)
