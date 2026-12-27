"""通过同一受控工具流程执行通用工具请求和固定月份偏移动作。"""
from copy import copy
from dataclasses import dataclass, replace
from typing import TypeVar

from ..action.base import ActionOutput
from ..action.tool_action import ToolAction, ToolInput, ToolResult
from ..core.base_agent import ConversableAgent
from ..core.errors import AgentBindingError
from ..core.message import AgentReviewInfo
from ..core.state import RunState
from ..resource.tool import MonthOffsetResult


@dataclass(frozen=True)
class DateRequest:
    month: str
    offset: int


RequestT = TypeVar("RequestT")


class _ToolAgent(ConversableAgent[RequestT, ActionOutput[ToolResult]]):
    input_type = ToolInput
    output_type = ToolResult

    def validate_bindings(self):
        super().validate_bindings()
        if (not isinstance(self.action, ToolAction) or self.action.name != "tool.invoke"
                or not callable(getattr(self.action.resource, "invoke", None))):
            raise AgentBindingError("工具角色需要可调用的工具资源")

    def prepare_bindings(self, bindings):
        if not isinstance(bindings.action, ToolAction):
            return bindings
        # 本地绑定副本，多个角色复用同一资源时不互相覆盖追踪和统计。
        action = copy(bindings.action)
        action.clock = bindings.clock
        action.span = lambda stage, **meta: bindings.pipeline.around(bindings.context, stage, **meta)
        return replace(bindings, action=action)

    def prepare_run(self):
        self.state = RunState()
        self.action.state = self.state


class ToolAgent(_ToolAgent[ToolInput]):
    """工具会话入口沿用资源注册名及参数检查。"""
    trace_name = "ToolAgent"
    request_type = ToolInput

    def act(self, response, *, runtime):
        return runtime.execute_action(self.action, response)


class DateAgent(_ToolAgent[DateRequest]):
    """日期角色只接受年月与偏移量，工具名称不可由调用方指定。"""
    trace_name = "DateAgent"
    request_type = DateRequest

    def act(self, response: DateRequest, *, runtime):
        payload = ToolInput("month_offset", {"month": response.month, "offset": response.offset})
        return runtime.execute_action(self.action, payload)

    def review(self, output):
        return AgentReviewInfo(isinstance(output.value, MonthOffsetResult))
