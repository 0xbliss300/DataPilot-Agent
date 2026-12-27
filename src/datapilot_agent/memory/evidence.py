"""主请求使用同轮成功委派核对业务条件，不保存查询结果。"""
from dataclasses import dataclass
import re

from .resolver import DATE, DIMENSION, METRIC, PAIR
from .temporal import month_range, offset_month, relative_month


ALIASES = {
    "净销售额": r"净销售额|净销售金额|净额",
    "订单数": r"订单(?:总?数(?:量)?|量)|总?单量",
    "退款金额": r"退款金额|退款总额|退款额",
    "实付金额": r"实付(?:金额|总额)?",
}
ISO_MONTH = re.compile(r"(\d{4})-(0[1-9]|1[0-2])(?![\d-])")
ISO_DAY = re.compile(r"(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)")
CONCEPT = re.compile(r"是什么|什么意思|怎么定义|定义是什么|如何计算|怎么计算|怎么算|计算公式|解释.{0,8}(?:概念|含义)")
ANALYSIS = re.compile(r"经营分析|月度分析|(?:季度|半年|全年|多月).{0,6}(?:分析|汇总)")
COMPARISON = re.compile(r"环比|同比|对比|比较|相比|变化率|下降|增长|涨幅|降幅")
CLARIFICATION = re.compile(r"^(?:请问|请先?(?:提供|补充|指定|确认|说明|选择)|你(?:想|要|希望)(?:查|看|统计))")
OTHER_DIMENSION = re.compile(r"按(渠道|店铺|地区|省份|城市|品类|商品|产品|订单状态|状态|用户|客户|周|季度|年)")
YEAR_PERIOD = re.compile(r"(\d{4})年(?:(上半年|下半年|(?:第)?[一二三四1-4]季度|[Qq][1-4]))?")
QUARTERS = {"一": 1, "二": 2, "三": 3, "四": 4}


@dataclass(frozen=True)
class Scope:
    """月份中的年份允许缺失，比较保持目标和基准的先后顺序。"""
    metrics: frozenset[str] = frozenset()
    months: tuple[tuple[int | None, int], ...] = ()
    dimensions: tuple[str, ...] | None = None
    comparison: bool = False
    days: tuple[int | None, ...] = ()

    def matches(self, evidence):
        if self.dimensions is not None and self.dimensions != evidence.dimensions:
            return False
        if self.comparison and not evidence.comparison:
            return False
        if self.months:
            if self.days != evidence.days:
                return False
            return len(self.months) == len(evidence.months) and all(
                am == bm and (ay is None or ay == by)
                for (ay, am), (by, bm) in zip(self.months, evidence.months)
            )
        return True


def scope_from(question, context, state=None):
    """优先读取澄清结果，也识别复杂问法中已有的常见指标和时间词。"""
    if state is not None:
        periods = tuple(p for p in (state.target, state.baseline) if p is not None)
        metrics = frozenset((state.metric,)) if state.metric else frozenset()
        if state.unit == "经营汇总":
            metrics = frozenset(ALIASES)
        return Scope(metrics, tuple((p.start.year, p.start.month) for p in periods),
                     state.dimensions, bool(state.comparison))
    text = ISO_DAY.sub(r"\1年\2月\3日", re.sub(r"\s+", "", question))
    text = ISO_MONTH.sub(r"\1年\2月", text)
    metrics = {metric.replace("订单数量", "订单数") for metric in METRIC.findall(text)}
    metrics.update(label for label, pattern in ALIASES.items() if re.search(pattern, text))
    if text.endswith("订单退款净销售额汇总"):
        metrics.update(ALIASES)
    periods = []
    days = []
    last_year = None
    for match in DATE.finditer(text):
        year, month = match.groups()
        if not 1 <= int(month) <= 12 or year == "0000":
            continue
        last_year = int(year) if year else last_year
        periods.append((last_year, int(month)))
        day = re.match(r"(\d{1,2})[日号]", text[match.end():])
        days.append(int(day[1]) if day else None)
    comparison = bool(COMPARISON.search(text) or PAIR.search(text) and "比" in text)
    if not periods and (relative := re.search(r"上(?:一?个)?月|本月|这个月", text)):
        target = relative_month(context.reference_date, context.timezone, -int(relative[0].startswith("上")))
        periods.append((target.start.year, target.start.month))
    if len(periods) == 1 and all(periods[0]) and (relative := re.search(r"环比|同比|(?:和|比|与)上月|去年同期", question)):
        target = month_range(*periods[0])
        base = offset_month(target, -12 if relative[0] in ("同比", "去年同期") else -1)
        periods.append((base.start.year, base.start.month))
        comparison = True
    dimension = DIMENSION.search(text)
    dimensions = (("月份",) if dimension[0] == "按月" else ("日期",)) if dimension else None
    if other_dimensions := OTHER_DIMENSION.findall(text):
        dimensions = (*dimensions, *other_dimensions) if dimensions else tuple(other_dimensions)
    if not periods and (year := YEAR_PERIOD.search(text)):
        start, end = 1, 12
        part = year[2]
        if part == "上半年":
            end = 6
        elif part == "下半年":
            start = 7
        elif part:
            quarter = part[-1] if part[0].lower() == "q" else part[-3]
            end = 3 * (QUARTERS[quarter] if quarter in QUARTERS else int(quarter))
            start = end - 2
        periods = [(int(year[1]), start), (int(year[1]), end)]
    return Scope(frozenset(metrics), tuple(periods), dimensions, comparison, tuple(days) if any(days) else ())


def explicit_data_request(question, scope):
    """概念解释可直接回答，明确的业务查数需要真实结果。"""
    return not CONCEPT.search(question) and bool(
        scope.metrics or ANALYSIS.search(question) or
        re.search(r"(?:查(?:询)?|统计|分析).{0,6}(?:订单|退款|实付|销售额)", question)
    )


def clarification_reply(reply):
    """未查数时只允许明确询问缺项的答复，禁止把混合数字结论写为成功。"""
    return bool(CLARIFICATION.match(reply.strip()) and not re.search(r"\d|\n|[。；;].+|[？?].+", reply.strip()))


def matching_scopes(required, scopes):
    """同一子查询的时间和粒度应完整匹配，指标可由多条匹配查询共同覆盖。"""
    matched = [scope for scope in scopes if required.matches(scope)]
    metrics = frozenset().union(*(scope.metrics for scope in matched))
    return bool(matched) and required.metrics <= metrics
