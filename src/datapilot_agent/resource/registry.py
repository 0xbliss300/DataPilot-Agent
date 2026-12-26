"""可信应用完成注册后冻结，再分配只含所需能力的视图。"""
from .base import Resource, SQLResource
from .types import ResourceInfo, ResourceType
from .errors import ResourceAlreadyRegistered, ResourceDenied, ResourceNotFound
from .pack import ResourcePack


class ResourceRegistry:
    def __init__(self):
        self._items = {}
        self._frozen = False

    def register(self, resource: Resource):
        """仅接受带类型的实例，拒绝覆盖和冻结后添加。"""
        if self._frozen:
            raise ResourceDenied("注册表已冻结")
        if not isinstance(resource, Resource) or not isinstance(resource.info, ResourceInfo):
            raise TypeError("资源缺少元信息")
        if resource.info.resource_type == ResourceType.SQL and (
                not isinstance(resource, SQLResource) or not callable(resource.execute)):
            raise TypeError("缺少查询能力")
        key = resource.info.name
        if key in self._items:
            raise ResourceAlreadyRegistered("资源已注册")
        self._items[key] = resource

    def freeze(self):
        self._frozen = True

    def contains(self, name):
        return name in self._items

    def list_resources(self):
        return tuple(r.info for r in self._items.values())

    def get(self, name):
        if not self.contains(name):
            raise ResourceNotFound("资源不存在")
        return self._items[name]

    def create_pack(self, allowed):
        if not self._frozen:
            raise ResourceDenied("请先冻结资源注册表")
        return ResourcePack({name: self.get(name) for name in allowed})
