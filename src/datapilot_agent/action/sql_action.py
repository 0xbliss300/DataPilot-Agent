from ..resource.base import Resource


class SQLAction:
    def __init__(self, resource: Resource, memory):
        self.resource = resource
        self.memory = memory

    def run(self, context, sql):
        return self.memory.once(context, sql, self.resource.execute)
