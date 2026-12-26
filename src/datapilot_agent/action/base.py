"""通用的单次动作协议与受约束的结果。"""
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, Protocol, TypeVar, runtime_checkable

from .results import QueryResult as QueryResult  # 兼容原有资源与调用方的导入。
from ..core.context import AgentContext

InputT = TypeVar("InputT", contravariant=True)
OutputT = TypeVar("OutputT")


class ActionStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    DENIED = "denied"
    NEED_CLARIFICATION = "need_clarification"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class ActionOutput(Generic[OutputT]):
    """保留旧的位置参数顺序。构造时拒绝不合法的状态组合。"""
    status: ActionStatus
    data: OutputT | None = None
    error_code: str | None = None
    message: str = ""
    retryable: bool = False
    warning_codes: tuple[str, ...] = ()

    def __post_init__(self):
        status = ActionStatus(self.status)
        object.__setattr__(self, "status", status)
        if not isinstance(self.message, str) or type(self.retryable) is not bool:
            raise ValueError("消息必须是字符串，重试标记必须是布尔值")
        if not isinstance(self.warning_codes, tuple) or any(
            not isinstance(code, str) or not code.strip() for code in self.warning_codes
        ):
            raise ValueError("警告码必须是非空字符串组成的元组")
        if status == ActionStatus.SUCCESS:
            if self.data is None or self.error_code is not None:
                raise ValueError("成功必须有数据且不能有错误码")
        elif not isinstance(self.error_code, str) or not self.error_code.strip():
            raise ValueError("非成功结果必须提供错误码")
        if self.retryable and status != ActionStatus.FAILED:
            raise ValueError("只有失败结果可以请求重试")
        if status in (ActionStatus.DENIED, ActionStatus.UNSUPPORTED) and self.data is not None:
            raise ValueError("拒绝和不支持的动作不能返回数据")

    @classmethod
    def success(cls, data: OutputT, *, warning_codes: tuple[str, ...] = ()) -> "ActionOutput[OutputT]":
        """返回业务数据和可选警告。"""
        return cls(ActionStatus.SUCCESS, data, warning_codes=warning_codes)

    @classmethod
    def failure(cls, error_code: str, message: str = "", *, data: OutputT | None = None,
                retryable: bool = False, warning_codes: tuple[str, ...] = ()) -> "ActionOutput[OutputT]":
        """返回失败分类，可附带探针结论。重试决策留给编排层。"""
        return cls(ActionStatus.FAILED, data, error_code, message, retryable, warning_codes)

    @classmethod
    def denied(cls, message: str = "", *, error_code: str = "DENIED") -> "ActionOutput[OutputT]":
        """权限拒绝直接停止，不返回业务数据。"""
        return cls(ActionStatus.DENIED, error_code=error_code, message=message)

    @classmethod
    def need_clarification(cls, message: str = "", *, data: OutputT | None = None) -> "ActionOutput[OutputT]":
        """返回澄清问题和待确认的业务状态。"""
        return cls(ActionStatus.NEED_CLARIFICATION, data, "CLARIFY", message)

    @classmethod
    def unsupported(cls, message: str = "", *, error_code: str = "UNSUPPORTED") -> "ActionOutput[OutputT]":
        """返回能力范围说明。"""
        return cls(ActionStatus.UNSUPPORTED, error_code=error_code, message=message)


@runtime_checkable
class Action(Protocol[InputT, OutputT]):
    """动作只执行一次，由调用方决定如何处理输出。"""
    name: str

    def run(self, context: AgentContext, payload: InputT) -> ActionOutput[OutputT]: ...
