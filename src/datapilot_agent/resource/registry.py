"""可信应用完成注册后冻结，再分配只含所需能力的视图。"""
from .base import Resource
from .errors import ResourceAlreadyRegistered, ResourceDenied, ResourceNotFound
from .pack import ResourcePack, _ResourceEntry


class ResourceRegistry:
    def __init__(self):
        self._items = {}
        self._frozen = False

    def register(self, resource: Resource):
        """仅接受带类型的实例，拒绝覆盖和冻结后添加。"""
        if self._frozen:
            raise ResourceDenied("注册表已冻结")
        entry = _ResourceEntry.capture(resource)
        key = entry.info.name
        if key in self._items:
            raise ResourceAlreadyRegistered("资源已注册")
        self._items[key] = entry

    def freeze(self):
        if self._frozen:
            return
        for name, entry in self._items.items():
            entry.resolve(name)
        for entry in self._items.values():
            entry.freeze()
        self._frozen = True

    def contains(self, name):
        return name in self._items

    def list_resources(self):
        return tuple(entry.info for entry in self._items.values())

    def get(self, name):
        if not self.contains(name):
            raise ResourceNotFound("资源不存在")
        return self._items[name].resolve(name)

    def create_pack(self, allowed):
        if not self._frozen:
            raise ResourceDenied("请先冻结资源注册表")
        entries = {}
        for name in allowed:
            self.get(name)
            entries[name] = self._items[name]
        return ResourcePack._from_entries(entries)
