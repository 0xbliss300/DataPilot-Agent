from decimal import Decimal

from .base import ActionOutput
from .payloads import RenderInput
from .results import RenderResult
from ..core.context import AgentContext
from ..core.errors import ContractViolationError

_WARNINGS = {"PROBE_ERROR": "探针运行失败，未完成复查。"}


def metric_input(result, metric, dimensions, business):
    """构造单指标展示输入。没有指定展示单位时，金额原值附上精确的元换算。"""
    if len(result.columns) != len(dimensions) + 1 or (not dimensions and len(result.rows) > 1):
        raise ContractViolationError("METRIC_MISMATCH", "查询结果与指标粒度不匹配。")
    unit = business.display_unit if business else ("笔" if metric == "订单数" else "分")
    summary = ""
    if not business and unit == "分" and not dimensions and result.rows:
        cents = result.rows[0][0]
        if type(cents) is int:
            summary = f"{metric}折合 {Decimal(cents) / 100:f} 元。"
    return RenderInput(result, metric=metric, display_unit=unit, dimensions=dimensions, summary=summary)


class RenderAction:
    name = "render"

    def __init__(self, labels=None):
        self.labels = labels

    def run(self, context: AgentContext, payload: RenderInput) -> ActionOutput[RenderResult]:
        """渲染已核对的整数金额，可按要求转元，保留 NULL。"""
        output = payload.result
        labels = payload.labels or self.labels or output.columns
        if len(labels) != len(output.columns):
            return ActionOutput.failure("INVALID_INPUT", "标题数与查询列数不一致")

        # 原始缓存与校验始终使用整数分，只有明确的单指标金额才在展示时换算。
        rows = output.rows
        # 双月参考查询自带月份列，单月仅在明确分组时接受日期或月份列。
        dimensions = ("月份",) if payload.unit else payload.dimensions
        expected_width = len(dimensions) + 1
        if (not payload.unit and len(labels) == expected_width and not (payload.labels or self.labels)
                and payload.metric and payload.display_unit in ("分", "笔", "元")):
            labels = (*dimensions, f"{payload.metric}（{payload.display_unit}）")
        if payload.metric in ("净销售额", "实付金额", "退款金额") and payload.display_unit == "元":
            if len(output.columns) != expected_width:
                return ActionOutput.failure("INVALID_ROWS", "无法识别需要换算的金额列")
            if any(values[-1] is not None and type(values[-1]) is not int for values in rows):
                return ActionOutput.failure("INVALID_ROWS", "金额必须为整数分")
            labels = (*labels[:-1], payload.metric + "（元）")
            rows = [(*values[:-1], None if values[-1] is None else f"{Decimal(values[-1])/100:.2f}")
                    for values in rows]

        def row(values):
            cells = ("NULL" if x is None else str(x).replace("|", "\\|").replace("\n", " ")
                     for x in values)
            return "| " + " | ".join(cells) + " |"

        lines = [row(labels), row(["---:"] * len(output.columns))]
        lines.extend(row(values) for values in rows)
        if not output.rows:
            lines.append("没有匹配记录")
        if payload.summary:
            lines.append(payload.summary)
        for warning in payload.warnings:
            lines.extend(("", _WARNINGS.get(warning, warning)))
        return ActionOutput.success(RenderResult("\n".join(lines)), warning_codes=payload.warnings)
