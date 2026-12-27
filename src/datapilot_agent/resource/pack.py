"""授权视图只持有获准实例，不能由子请求取回完整注册表。"""
from dataclasses import dataclass, replace
from inspect import signature
from types import MappingProxyType

from .base import Resource
from .errors import ResourceDenied
from .types import ResourceInfo, ResourceType


# 只绑定实际调用参数，组装阶段不会执行查询、探针或工具处理函数。
_CAPABILITIES = {
    ResourceType.SQL: (("execute", ("SELECT 1",), {"timeout_seconds": 1, "max_rows": 1}),),
    ResourceType.SCHEMA: (("tables", (), {}), ("prompt_rules", ("v1",), {}),
                          ("allowed_columns", (), {}), ("describe", (), {}),
                          ("get_table", ("orders",), {}), ("get_columns", ("orders",), {}),
                          ("get_relations", (), {}), ("to_prompt", (), {})),
    ResourceType.PROBE: (("snapshot", ((), ()), {}),),
    ResourceType.TOOL: (("freeze", (), {}), ("list_tools", (), {}), ("describe", ("tool",), {}),
                        ("invoke", ("tool", {}, None), {"state": None, "event": None, "clock": None})),
}


@dataclass(frozen=True)
class _ResourceEntry:
    resource: Resource
    info: ResourceInfo

    @classmethod
    def capture(cls, resource):
        info = getattr(resource, "info", None)
        if isinstance(resource, type) or not isinstance(info, ResourceInfo):
            raise TypeError("资源缺少元信息")
        for method, args, kwargs in _CAPABILITIES[info.resource_type]:
            try:
                signature(getattr(resource, method, None)).bind(*args, **kwargs)
            except (TypeError, ValueError):
                raise TypeError(f"缺少 {info.resource_type} 资源能力：{method}") from None
        return cls(resource, replace(info))

    def freeze(self):
        if self.info.resource_type == ResourceType.TOOL:
            self.resource.freeze()

    def resolve(self, name, expected=None):
        """授权只以登记信息为准，实例的元信息发生变化时拒绝访问。"""
        current = getattr(self.resource, "info", None)
        if (name != self.info.name or not isinstance(current, ResourceInfo)
                or current != self.info
                or (expected is not None and self.info.resource_type != expected)):
            raise ResourceDenied("资源未授权或能力不匹配")
        return self.resource


class ResourcePack:
    def __init__(self, resources):
        entries = {}
        for name, resource in dict(resources).items():
            entry = _ResourceEntry.capture(resource)
            if name != entry.info.name:
                raise ResourceDenied("资源未授权或能力不匹配")
            entries[name] = entry
        for entry in entries.values():
            entry.freeze()
        self._entries = MappingProxyType(entries)

    @classmethod
    def _from_entries(cls, entries):
        pack = cls({})
        pack._entries = MappingProxyType(entries)
        return pack

    def get(self, name, expected=None):
        """隐藏未知资源和未授权资源之间的差异。"""
        entry = self._entries.get(name)
        if entry is None:
            raise ResourceDenied("资源未授权或能力不匹配")
        return entry.resolve(name, expected)

    def restrict(self, allowed):
        """子视图只能收紧已有权限。"""
        entries = {}
        for name in allowed:
            self.get(name)
            entries[name] = self._entries[name]
        return ResourcePack._from_entries(entries)
