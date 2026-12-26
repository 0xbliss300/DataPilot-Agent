"""本地工具通过已有 ActionExecutor 管道，预算只扣一次。"""
from contextlib import nullcontext
from dataclasses import dataclass
from .base import ActionOutput
from ..resource.errors import ResourceDenied, ResourceValidationError, ResourceExecutionError


@dataclass(frozen=True)
class ToolInput:
    name: str
    arguments: dict


@dataclass(frozen=True)
class ToolResult:
    value: object


class ToolAction:
    name = "tool.invoke"

    def __init__(self, resource, *, state=None, span=None, clock=None):
        self.resource, self.state = resource, state
        self.span, self.clock = span, clock

    def run(self, context, payload: ToolInput) -> ActionOutput[ToolResult]:
        """返回分类错误，不回显参数、工具异常或未授权的名称。"""
        trace = self.span(self.name, agent="ToolAction") if self.span else nullcontext({})
        with trace as event:
            try:
                result = self.resource.invoke(payload.name, payload.arguments, context,
                                              state=self.state, event=event, clock=self.clock)
                output = ActionOutput.success(ToolResult(result))
                if payload.name == "month_offset":
                    event["tool_name"] = payload.name
            except ResourceDenied:
                output = ActionOutput.denied("工具未获授权", error_code="TOOL_NOT_ALLOWED")
            except ResourceValidationError:
                output = ActionOutput.denied("工具参数无效", error_code="INVALID_INPUT")
            except ResourceExecutionError:
                output = ActionOutput.failure("TOOL_ERROR", "工具执行失败")
            event.update(status=output.status.value, error_code=output.error_code)
            return output
