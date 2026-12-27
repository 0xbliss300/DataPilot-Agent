"""资源能力、授权视图与注册入口。"""
from .base import Resource, SQLResource
from .pack import ResourcePack
from .registry import ResourceRegistry
from .stats import ResourceStats
from .types import QueryResult, ResourceInfo, ResourceType


__all__ = [
    "Resource", "SQLResource", "ResourcePack", "ResourcePolicy", "ResourceRegistry",
    "ResourceStats", "QueryResult", "ResourceInfo", "ResourceType",
]


def __getattr__(name):
    # 资源错误与协议的调用方无需初始化 SQL 表列策略。
    if name == "ResourcePolicy":
        from .policy import ResourcePolicy
        return ResourcePolicy
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
