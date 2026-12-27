"""一次装配绑定一个请求，生命周期和业务执行结果分别管理。"""
from dataclasses import dataclass, fields, is_dataclass
from enum import StrEnum
from typing import Callable

from .context import AgentContext
from .middleware import MiddlewarePipeline
from ..action.base import Action
from ..llm.base import ModelClient
from ..memory import AgentMemory


class AgentLifecycle(StrEnum):
    NEW = "new"
    BOUND = "bound"
    BUILT = "built"
    RUNNING = "running"


@dataclass(frozen=True)
class AgentBindings:
    context: AgentContext
    memory: AgentMemory
    client: ModelClient | None
    action: Action
    pipeline: MiddlewarePipeline
    clock: Callable[[], float]


def request_key(value):
    """为结构化请求生成独立的值快照，保留字段类型和集合的比较语义。"""
    kind = type(value)
    if value is None or kind in (str, bytes, bool, int, float):
        return kind, value
    if is_dataclass(value) and not isinstance(value, type):
        return kind, tuple(request_key(getattr(value, field.name)) for field in fields(value))
    if kind is dict:
        return kind, frozenset((request_key(key), request_key(item)) for key, item in value.items())
    if kind in (tuple, list):
        return kind, tuple(request_key(item) for item in value)
    if kind in (set, frozenset):
        return kind, frozenset(request_key(item) for item in value)
    # 无法观察值语义的对象仅可首轮使用，角色可显式定义自己的请求键。
    return kind, object()
