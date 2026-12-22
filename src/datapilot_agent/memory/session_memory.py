from collections import defaultdict


class AgentMemory:
    def __init__(self):
        self.history = defaultdict(list)
        self.results = {}

    def once(self, context, sql, execute):
        key = context.conv_id, context.request_id, sql
        if key not in self.results:
            self.results[key] = execute(sql)
        return self.results[key]
