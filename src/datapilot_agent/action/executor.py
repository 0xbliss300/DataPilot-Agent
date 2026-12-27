"""显式绑定动作实例和输入输出类型，一次调用只经过一次中间件管道。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Generic, TypeVar, is_typeddict

from .base import Action, ActionOutput, InputT, OutputT
from ..core.context import AgentContext

if TYPE_CHECKING:
    from ..core.middleware import MiddlewarePipeline
    from ..resource.base import QueryDenied


SpecInputT = TypeVar("SpecInputT")


@dataclass(frozen=True)
class ActionSpec(Generic[SpecInputT, OutputT]):
    """声明一个动作实例及其精确的运行时输入和输出类型。"""

    action: Action[SpecInputT, OutputT]
    input_type: type[SpecInputT]
    output_type: type[OutputT]


class ActionExecutor:
    def __init__(self, pipeline: MiddlewarePipeline):
        self.pipeline = pipeline
        self._actions: dict[str, ActionSpec] = {}

    def register(self, action: Action[InputT, OutputT], input_type: type[InputT],
                 output_type: type[OutputT]) -> None:
        """显式注册受信实例和数据类型。拒绝无效声明和重名覆盖。"""
        self.register_spec(ActionSpec(action, input_type, output_type))

    def register_spec(self, spec: ActionSpec[SpecInputT, OutputT]) -> None:
        """验证并注册规格。无效声明抛出 TypeError，重复实例或名称抛出 ValueError。"""
        if not isinstance(spec, ActionSpec):
            raise TypeError("必须提供 ActionSpec")
        action = spec.action
        if isinstance(action, type) or not isinstance(action, Action) or not callable(action.run):
            raise TypeError("必须提供声明 name 和 run 的动作实例")
        name = action.name
        if type(name) is not str or not name.strip():
            raise ValueError("动作名不能为空")
        for payload_type in (spec.input_type, spec.output_type):
            # Any、TypedDict 和协议能通过 type 检查，但不能成为精确匹配的载荷类型。
            if (not isinstance(payload_type, type) or payload_type is Any
                    or is_typeddict(payload_type) or getattr(payload_type, "_is_protocol", False)):
                raise TypeError("必须注册具体的输入和输出类型")
        if name in self._actions or any(binding.action is action for binding in self._actions.values()):
            raise ValueError("动作已注册")
        self._actions[name] = spec

    def execute(self, context: AgentContext, action: Action[InputT, OutputT], payload: InputT,
                *, stage: str = "", attempt: int = 0, candidate_id: str = "",
                on_denied: Callable[[QueryDenied], object] | None = None) -> ActionOutput[OutputT]:
        """按实例身份执行一次。拒绝未注册动作，类型不符抛 TypeError，运行异常原样上抛。"""
        from ..core.middleware import ActionCall

        name = getattr(action, "name", None)
        binding = self._actions.get(name) if type(name) is str else None
        if binding is None or binding.action is not action:
            return ActionOutput.denied("动作实例未注册")
        if type(payload) is not binding.input_type:
            raise TypeError("动作输入类型错误")

        def checked(output):
            if not isinstance(output, ActionOutput):
                raise TypeError("动作必须返回 ActionOutput")
            if output.data is not None and type(output.data) is not binding.output_type:
                raise TypeError("动作输出数据类型错误")
            return output

        def denied(exc):
            # 回调供页面和统计观察拒绝事件，拒绝结果统一取自守卫。
            output = ActionOutput.denied(str(exc))
            if on_denied is not None:
                on_denied(exc)
            return output

        call = ActionCall(name, payload, stage, attempt, candidate_id)
        return self.pipeline.run_action(
            context, call, lambda: checked(action.run(context, payload)), on_denied=denied,
        )
