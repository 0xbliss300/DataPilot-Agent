"""授权视图只持有获准实例，不能由子请求取回完整注册表。"""
from types import MappingProxyType
from .errors import ResourceDenied


class ResourcePack:
    def __init__(self, resources):
        self._resources = MappingProxyType(dict(resources))

    def get(self, name, expected=None):
        """隐藏未知资源和未授权资源之间的差异。"""
        resource = self._resources.get(name)
        if resource is None or (expected is not None and resource.info.resource_type != expected):
            raise ResourceDenied("资源未授权或能力不匹配")
        return resource

    def restrict(self, allowed):
        """子视图只能收紧已有权限。"""
        return ResourcePack({key: self.get(key) for key in allowed})
