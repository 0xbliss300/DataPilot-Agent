"""一次装配绑定一个请求，生命周期和业务执行结果分别管理。"""
from dataclasses import dataclass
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
