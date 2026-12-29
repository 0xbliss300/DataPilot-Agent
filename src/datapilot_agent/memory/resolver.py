"""对可完整识别的问题合并业务条件。复杂问题保留原文交给既有 SQL 路径。"""
from dataclasses import replace
import re

from .temporal import month_range, offset_month, relative_month
from .types import BusinessState, FieldSource, PendingClarification


ALIASES = {
    "净销售额": r"净销售额|净销售金额|净额",
    "订单数": r"订单(?:总?数(?:量)?|量)|总?单量",
    "退款金额": r"退款金额|退款总额|退款额",
    "实付金额": r"实付(?:金额|总额)?",
}
ISO_MONTH = re.compile(r"(\d{4})-(0[1-9]|1[0-2])(?![\d-])")
ISO_DAY = re.compile(r"(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)")
METRIC = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in ALIASES.items()))
DATE = re.compile(r"(?:(\d{4})年)?(\d{1,2})月")
PAIR = re.compile(r"(\d{4}年)?\d{1,2}月(?:相比|比|和|与)(\d{4}年)?\d{1,2}月")
REMOVE = re.compile(r"(?:不再|取消|不|别|去掉)(?:比较|对比|同比|环比)了?|只看本月|只看当月")
SWITCH = re.compile(r"^(?:改为|改成|换为|换成|换到|改看|换看)")
DIMENSION = re.compile(r"按日|按天|按月")
# 只接收完整命中的词组。残留地域、产品、排名、原因等限定词时禁止降级成两月模板。
WORDS = re.compile(
    r"请问|查询|查一下|查|统计|按日|按天|按月|那(?:么)?|只看|看看|的|呢|怎么样|如何|是多少|多少|了|展示|显示|"
    r"下降|增长|变化|减少|增加|涨幅|降幅|变化率|和|与|相比|比较|对比|环比|同比|"
    r"去年同期|去年|同期|本月|这个月|上个月|上月|上一个月|百分比|金额|数量|单位[为：:]?|"
    r"按|分|元|笔|比|[，, ]"
)


def normalize_dates(text):
    """日期先于月份转换，避免将具体日误读为全月。"""
    return ISO_MONTH.sub(r"\1年\2月", ISO_DAY.sub(r"\1年\2月\3日", text))


def metric_names(text):
    """保留用户提及指标的顺序，解析与证据检查共用标准名称。"""
    return [match.lastgroup for match in METRIC.finditer(text)]


class Draft:
    """局部合并器。每个字段随值一起更新来源，移除值时也移除来源。"""

    def __init__(self, base: BusinessState, turn: int):
        self.state = base
        self.turn = turn
        self.sources = {
            s.field: FieldSource(s.field, "inherited", s.turn, s.original_kind or s.kind)
            for s in base.sources
        }

    def set(self, field, value, kind="explicit"):
        self.state = replace(self.state, **{field: value})
        if value:
            self.sources[field] = FieldSource(field, kind, self.turn)
        else:
            self.sources.pop(field, None)

    def finish(self, permission_version):
        return replace(self.state, permission_version=permission_version, sources=tuple(self.sources.values()))


def authorized(state: BusinessState, columns) -> bool:
    """以本轮授权字段检查指标和日期归属，历史快照不能提供权限。"""
    if columns is None or not state.metric:
        return True
    orders = set(columns.get("orders", ()))
    if "day" not in orders:
        return False
    if state.metric in ("净销售额", "实付金额") and "paid_cents" not in orders:
        return False
    if state.metric in ("净销售额", "退款金额"):
        return "id" in orders and {"order_id", "cents"} <= set(columns.get("refunds", ()))
    return state.metric == "实付金额" or (state.metric == "订单数" and "id" in orders)


def _metric(draft, metric):
    if not metric:
        return
    old = draft.state
    draft.set("metric", metric)
    storage = "笔" if metric == "订单数" else "分"
    draft.set("storage_unit", storage, "schema")
    if old.storage_unit != storage:
        draft.set("display_unit", storage, "default")
        if old.unit in ("金额", "数量"):
            draft.set("unit", "数量" if storage == "笔" else "金额", "default")
    if old.metric != metric:
        draft.set("refund_basis", "下单日" if metric in ("净销售额", "退款金额") else "", "schema")
        if old.dimensions and old.dimensions not in (("月份",), ("日期",)):
            draft.set("dimensions", ())
        if old.unit == "经营汇总":
            draft.set("unit", "数量" if storage == "笔" else "金额", "default")


def _dates(draft, text, dates, relative, reference_date, timezone, pending):
    old = draft.state
    year = re.search(r"(\d{4})年", text)
    baseline_only = re.fullmatch(r"(?:和|与|比|相比|基准月(?:为|是)?)?(?:\d{4}年)?\d{1,2}月(?:相比|比|比较|对比)?", text)
    filling_baseline = pending and "baseline" in pending.missing_fields and old.target
    if (len(dates) == 1 and baseline_only and (filling_baseline or
            text.startswith(("和", "与", "比", "相比", "基准月")) or text.endswith(("比", "比较")))):
        y, m = dates[0]
        draft.set("baseline_month", int(m))
        draft.set("baseline", month_range(int(y or old.year), int(m)) if y or old.year else None)
        draft.set("comparison", "指定月份")
        return
    if relative:
        if reference_date is None:
            draft.set("target", None)
            draft.set("month", None)
            draft.set("year", None)
            return
        target = relative_month(reference_date, timezone, 0 if relative in ("本月", "这个月") else -1)
        draft.set("year", target.start.year, "derived")
        draft.set("month", target.start.month, "derived")
        draft.set("target", target, "derived")
    elif dates or year:
        if year:
            draft.set("year", int(year[1]))
        if dates:
            draft.set("month", int(dates[0][1]))
        if draft.state.year and draft.state.month:
            draft.set("target", month_range(draft.state.year, draft.state.month))

    if len(dates) == 2:
        y, m = dates[1]
        draft.set("baseline_month", int(m))
        draft.set("baseline", month_range(int(y or draft.state.year), int(m)) if y or draft.state.year else None)
        draft.set("comparison", "指定月份")
    elif "去年" in text and "同期" not in text:
        draft.set("comparison", "去年")
        draft.set("baseline", None)
        draft.set("baseline_month", None)
    elif "同比" in text or "同期" in text:
        draft.set("comparison", "同比")
    elif "环比" in text or ("上月" in text and not relative):
        draft.set("comparison", "环比")
    elif re.search("下降|变化|增长|减少|增加|涨幅|降幅|比较|对比", text) and not old.comparison:
        draft.set("comparison", "待指定")

    state = draft.state
    if state.comparison in ("同比", "环比"):
        # 仅目标月或比较方式改变时重算。单独换单位时保留推导的原始轮次。
        if state.target != old.target or state.comparison != old.comparison:
            draft.set("baseline_month", None)
            draft.set("baseline", offset_month(state.target, -12 if state.comparison == "同比" else -1)
                      if state.target else None, "derived")
    elif state.comparison == "指定月份" and state.baseline_month and state.year and not state.baseline:
        draft.set("baseline", month_range(state.year, state.baseline_month), "derived")


def _presentation(draft, text, report, monthly, require_unit):
    state = draft.state
    display = re.search(r"(?<!百)(分(?!比)|元|笔)", text)
    count = state.metric == "订单数"
    if display:
        if count != (display[1] == "笔"):
            return False
        draft.set("display_unit", display[1])
    if report or monthly:
        draft.set("unit", "经营汇总" if report else "月度")
    elif re.search("百分比|涨幅|降幅|变化率", text):
        draft.set("unit", "百分比")
        if not state.comparison:
            draft.set("comparison", "待指定")
    elif "金额" in text or "数量" in text:
        if count != ("数量" in text):
            return False
        draft.set("unit", "数量" if count else "金额")
    elif state.comparison and not state.unit and not require_unit:
        draft.set("unit", "数量" if count else "金额", "default")
    if draft.state.comparison:
        if not state.dimensions:
            draft.set("dimensions", ("月份",), "explicit" if monthly else "derived")
    return True


def resolve_business(text, payload, permission_version):
    """合并单月或两月问题，返回状态及缺项。无法完整识别返回 None，非法日期抛 ValueError。"""
    text = normalize_dates(text)
    pending = payload.pending
    prior = pending.state if pending else payload.confirmed
    if text == "数量" and not prior and not payload.pending_comparison:
        return None
    if payload.pending_comparison and not prior:
        prior = BusinessState(metric="净销售额", comparison="待指定", storage_unit="分", display_unit="分")
        pending = PendingClarification(prior, ("target", "baseline", "unit"))
    switch = bool(SWITCH.match(text))
    text = SWITCH.sub("", text).replace("上一个月", "上月").replace("上个月", "上月")
    # 只有明确的相对年表达才允许使用参考年。裸月份必须追问或继承。
    relative_year = re.search(r"(今年|去年)(?=\d{1,2}月)", text)
    if relative_year:
        if payload.reference_date is None:
            text = text.replace(relative_year[1], "")
            prior = None
        else:
            ref = relative_month(payload.reference_date, payload.timezone)
            text = text.replace(relative_year[1], f"{ref.start.year - (relative_year[1] == '去年')}年")
    report = bool(re.fullmatch(PAIR.pattern + "订单退款净销售额汇总", text))
    monthly = bool(re.fullmatch("按月统计" + PAIR.pattern + "的?净销售额(?:，列出月份和净销售额)?", text))
    if report:
        text = text.replace("订单退款净销售额汇总", "净销售额")
    if monthly:
        text = text.split("，")[0]
    metrics = metric_names(text)
    metric = metrics[0] if metrics else ""
    dates = DATE.findall(text)
    year = re.search(r"\d{4}年", text)
    remove = bool(REMOVE.search(text))
    body = METRIC.sub("", REMOVE.sub("", text))
    rest = DATE.sub("", body)
    if len(metrics) > 1 or len(dates) > 2 or (len(dates) == 2 and not PAIR.search(text)):
        return None
    if WORDS.sub("", re.sub(r"\d{4}年|基准月(?:为|是)?", "", rest)):
        return None
    if any(not 1 <= int(m) <= 12 or y == "0000" for y, m in dates):
        raise ValueError("年月无效")
    relative = re.search(r"上月|本月|这个月", body)
    comparison = re.search("同比|环比|去年|同期|下降|变化|增长|减少|增加|涨幅|降幅|和上月|与上月|上月比|比较|对比", body)
    if dates or re.search("和上月|与上月|上月比|比上月", body) or (
            pending and "baseline" in pending.missing_fields and not metric):
        relative = None
    dimension = DIMENSION.search(body)
    if not (dates or year or metric or comparison or relative or remove or dimension or
            re.search("金额|数量|百分比|分|元|笔|上月", body)):
        return None

    # 完整新问题独立解析，避免前一主题的基准月或单位流入。裸指标仍允许全库统计。
    fresh = bool(metric and not switch and (year or relative or not prior or
                 (not dates and not re.search("去年|同比|环比|上月|同期", body))))
    answering_metric = bool(pending and "metric" in pending.missing_fields and metric and not dates and not relative)
    if answering_metric:
        fresh = False
    elif metric and not (dates or year or relative or comparison or switch) and not remove:
        return None
    if fresh or prior is None:
        prior = BusinessState()
        pending = None
    if prior.permission_version and prior.permission_version != permission_version:
        raise PermissionError("授权已变更")
    draft = Draft(prior, payload.turn)
    _metric(draft, metric)
    _dates(draft, body, dates, relative[0] if relative else None, payload.reference_date, payload.timezone, pending)
    if relative_year and draft.state.target:
        draft.set("year", draft.state.year, "derived")
        draft.set("target", draft.state.target, "derived")
    if remove:
        for field, value in (("baseline", None), ("baseline_month", None), ("comparison", ""), ("unit", "")):
            draft.set(field, value)
        # 取消比较只移除为比较临时推导的月份维度。
        source = draft.sources.get("dimensions")
        if source and (source.original_kind or source.kind) == "derived":
            draft.set("dimensions", ())
    if dimension:
        draft.set("dimensions", ("月份",) if dimension[0] == "按月" else ("日期",))
    # 旧的无日期比较流程要求显式选择单位。指定目标月份的相对比较默认显示差值。
    need_unit = bool((pending and "unit" in pending.missing_fields) or
                     (not dates and not prior.target and not relative and draft.state.comparison == "待指定"))
    compatible = _presentation(draft, body, report, monthly, need_unit)
    state = draft.finish(permission_version)
    if not authorized(state, payload.allowed_columns):
        raise PermissionError("缺少所需字段")
    missing = []
    if not state.metric:
        missing.append("metric")
    if not state.target:
        missing.append("year" if state.month else "target")
    if state.comparison == "去年":
        missing.append("comparison")
    elif state.comparison == "待指定" or (state.comparison == "指定月份" and
                                     (not state.baseline_month or (state.target and state.target == state.baseline))):
        missing.append("baseline")
    if not compatible or (state.comparison and not state.unit):
        missing.append("unit")
    return state, tuple(missing)


def merge_commerce(previous, changes, turn, version):
    """按用户操作替换指定字段，保留其他条件的来源，引用只在新查询完成时重建。"""
    draft = Draft(previous, turn)
    for key, value in changes.items():
        draft.set(key, value)
    return replace(draft.finish(version), ranking=())
