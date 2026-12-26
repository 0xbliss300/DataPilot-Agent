from .base import ActionOutput
from .payloads import RenderInput
from .results import RenderResult
from ..core.context import AgentContext

_WARNINGS = {"PROBE_ERROR": "探针运行失败，未完成复查。"}


class RenderAction:
    name = "render"

    def __init__(self, labels=None):
        self.labels = labels

    def run(self, context: AgentContext, payload: RenderInput) -> ActionOutput[RenderResult]:
        """渲染缓存结果，保留原始金额单位和 NULL。"""
        output = payload.result
        labels = payload.labels or self.labels or output.columns
        if len(labels) != len(output.columns):
            return ActionOutput.failure("INVALID_INPUT", "标题数与查询列数不一致")

        def row(values):
            cells = ("NULL" if x is None else str(x).replace("|", "\\|").replace("\n", " ")
                     for x in values)
            return "| " + " | ".join(cells) + " |"

        lines = [row(labels), row(["---:"] * len(output.columns))]
        lines.extend(row(values) for values in output.rows)
        if not output.rows:
            lines.append("没有匹配记录")
        if payload.summary:
            lines.append(payload.summary)
        for warning in payload.warnings:
            lines.extend(("", _WARNINGS.get(warning, warning)))
        return ActionOutput.success(RenderResult("\n".join(lines)), warning_codes=payload.warnings)
