from ..core.agent import Agent


class UserProxyAgent(Agent):
    def __init__(self, analyst):
        self.analyst = analyst

    def receive(self, request):
        return self.send(self.analyst, request)
