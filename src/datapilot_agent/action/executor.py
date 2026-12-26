"""显式绑定动作实例和输入输出类型，一次调用只经过一次中间件管道。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from .base import Action, ActionOutput, InputT, OutputT
from ..core.context import AgentContext

if TYPE_CHECKING:
    from ..core.middleware import MiddlewarePipeline
    from ..resource.base import QueryDenied


@dataclass(frozen=True)
class _Registration:
    action: Action
    input_type: type
    output_type: type


class ActionExecutor:
    def __init__(self, pipeline: MiddlewarePipeline):
        self.pipeline = pipeline
        self._actions: dict[str, _Registration] = {}

    def register(self, action: Action[InputT, OutputT], input_type: type[InputT],
                 output_type: type[OutputT]) -> None:
        """显式注册受信实例和数据类型。拒绝无效声明和重名覆盖。"""
        if not isinstance(action, Action) or not callable(action.run):
            raise TypeError("动作必须声明 name 和 run")
        if type(action.name) is not str or not action.name.strip():
            raise ValueError("动作名不能为空")
        if not isinstance(input_type, type) or not isinstance(output_type, type):
            raise TypeError("必须注册具体的输入和输出类型")
        if action.name in self._actions:
            raise ValueError("动作已注册")
        self._actions[action.name] = _Registration(action, input_type, output_type)

    def execute(self, context: AgentContext, action: Action[InputT, OutputT], payload: InputT,
                *, stage: str = "", attempt: int = 0, candidate_id: str = "",
                on_denied: Callable[[QueryDenied], ActionOutput[OutputT]] | None = None) -> ActionOutput[OutputT]:
        """按实例身份执行一次。拒绝未注册动作，类型不符抛 TypeError，运行异常原样上抛。"""
        # 中间件依赖资源层，资源层也从本包导入 QueryResult。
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
            # 页面可观察拒绝信息，但不能覆盖守卫结论或让后置钩子收到成功结果。
            if on_denied is not None:
                output = on_denied(exc)
                if type(output) is ActionOutput and output.status == "denied":
                    return output
            return ActionOutput.denied(str(exc))

        call = ActionCall(name, payload, stage, attempt, candidate_id)
        return self.pipeline.run_action(
            context, call, lambda: checked(action.run(context, payload)), on_denied=denied,
        )
