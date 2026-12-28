"""一次查询的业务约束。仅识别可完整解释的问题，不继承未知筛选条件。"""
from dataclasses import dataclass
from datetime import date, timedelta
import re

from .metrics import METRICS
from ..memory.temporal import month_range
from ..memory.types import DateRange
from ..memory.resolver import normalize_dates


@dataclass(frozen=True)
class SemanticSpec:
    metric: str
    dimension: str = ""
    period: DateRange | None = None
    order_id: int | None = None
    empty_policy: str = "NULL"
    include_zero: bool = False
    sort: str = ""

    @property
    def distinct(self):
        return self.metric == "退款订单数"

    @property
    def grain(self):
        return self.dimension or "总计"

    def instructions(self):
        """输出约束，不传递参考 SQL、样本或期望值。"""
        metric = METRICS[self.metric]
        lines = [f"统计{self.metric}（{metric.unit}），粒度为{self.grain}。{metric.hint}"]
        if self.period:
            lines.append(f"按下单日筛选，起始日 {self.period.start} 包含，截止边界 {self.period.end} 不包含。")
        if self.include_zero:
            lines.append("保留未退款订单，未匹配的退款按零处理。")
        if self.dimension:
            lines.append("按" + self.dimension + "分别计算，先输出分组键，再输出指标。")
        else:
            lines.append("仅输出一个汇总值。无匹配数据时" +
                         ("返回零。" if self.empty_policy == "ZERO" else "保留 NULL。"))
        return lines


_DAY = r"(\d{4})年(\d{1,2})月(\d{1,2})日"
_RANGE = re.compile(_DAY + r"(?:至|到)(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日(含首尾|包含首尾|含两端|不含末日|不含截止日)?")
_MONTH = re.compile(r"(\d{4})年(\d{1,2})月(?!\d)")
_ID = re.compile(r"(?:订单)?编号(?:为|是|等于)?(\d{1,17})")
# 消去已知词后仍有残留的限制词时，不为开放查询生成参考条件。
_WORDS = re.compile(
    r"请问|请|查询|统计|计算|求|返回|列出|显示|给出|所有|全部|每个|每笔|每一笔|各|每|分别|对应|"
    r"使用|用|cte|先|再|预汇总|汇总|按|关联|订单|编号|下单日|日期|笔数|数量|总数|数|"
    r"实付|净销售额|净销售金额|净额|退款|金额|总额|次数|记录|总|合计|之和|一共|总共|"
    r"没有数据|无数据|没有记录|无记录|没有|无|时|保留|包含|包括|零次|零|0|空值|null|"
    r"升序|降序|排序|去重|当天|整月|单位|多少|是|为|有|的|和|及|与|分|笔|次|"
    r"[，,、。？?（）()：:]", re.I)


def _period(text):
    interval = _RANGE.search(text)
    if interval:
        y, m, d, year, month, day, edge = interval.groups()
        if not edge:
            return None, text
        start = date(int(y), int(m), int(d))
        end = date(int(year or y), int(month), int(day))
        if not edge.startswith("不含"):
            end += timedelta(days=1)
        return DateRange(start, end), _RANGE.sub("", text, count=1)
    single = re.search(_DAY, text)
    if single:
        start = date(*map(int, single.groups()))
        return DateRange(start, start + timedelta(days=1)), re.sub(_DAY, "", text, count=1)
    month = _MONTH.search(text)
    if month:
        return month_range(int(month[1]), int(month[2])), _MONTH.sub("", text, count=1)
    return None, text


def resolve_spec(question, state=None):
    """复用已解析的会话指标和区间。无法确定范围、排序或统计对象时返回 None。"""
    if state and state.target:
        if state.baseline or state.metric not in METRICS or state.dimensions not in ((), ("月份",), ("日期",)):
            return None
        return SemanticSpec(state.metric, next(iter(state.dimensions), ""), state.target,
                            empty_policy=METRICS[state.metric].empty_policy)
    text = normalize_dates(re.sub(r"\s+", "", question))
    try:
        period, body = _period(text)
    except (ValueError, OverflowError):
        return None
    oid = _ID.search(body)
    order_id = int(oid[1]) if oid else None
    body = _ID.sub("", body, count=1)
    dimension = ""
    for pattern, key in ((r"按月|每个月|每月", "月份"), (r"按下单日|每个下单日|按日|按天", "日期"),
                         (r"每(?:个|笔|一笔)订单|各订单|所有订单编号和|按订单编号", "订单编号")):
        if re.search(pattern, body):
            dimension = key
            if key != "订单编号":
                body = re.sub(pattern, "", body)
            break
    if _WORDS.sub("", body) or re.search(r"最高|最低|超过|不少于|最多|最少|按金额|按次数", body):
        return None
    if re.search("净销售额|净销售金额|净额", body):
        metric = "净销售额"
    elif "退款订单数" in body or "有退款的订单" in body and "去重" in body:
        metric = "退款订单数"
    elif "退款次数" in body or re.search(r"退款记录总?笔数|退款多少次", body):
        metric = "退款次数"
    elif "实付" in body and re.search("合计|汇总|总|之和|多少|金额", body):
        metric = "实付金额"
    elif re.search("退款金额|退款总额|退款多少分|汇总退款分", body):
        metric = "退款金额"
    elif re.search("订单总?数|订单笔数|订单量", body):
        metric = "订单数"
    else:
        return None
    if (("实付" in body and "退款" in body) or
            ("有退款的订单" in body and metric != "退款订单数") or
            ("净" in body and re.search("退款金额|实付金额|退款次数", body)) or
            ("去重" in body and metric != "退款订单数") or
            ("订单编号" in body and not dimension and order_id is None) or
            (metric != "订单数" and re.search("订单数量|订单数和|和订单数", body)) or
            re.search("没有退款的|只统计|有退款的编号|按退款|按实付|按净额", body)):
        return None
    sorting = "DESC" if "降序" in body else "ASC" if "升序" in body else ""
    if (sorting and not dimension) or ("升序" in body and "降序" in body):
        return None
    if "退款次数" in body and "退款金额" in body:
        return None
    empty = METRICS[metric].empty_policy
    if re.search("NULL|空值", body, re.I):
        if METRICS[metric].unit != "分" or re.search("返回零|返回0|按零", body):
            return None
        empty = "NULL"
    elif re.search("返回零|返回0|按零", body):
        empty = "ZERO"
    include = metric in ("退款金额", "退款次数", "净销售额") and bool(
        re.search("包含零|包括零|每个订单|每笔订单|所有订单|无退款", body))
    if dimension == "订单编号" and metric.startswith("退款") and not include:
        return None
    return SemanticSpec(metric, dimension, period, order_id, empty, include, sorting)
