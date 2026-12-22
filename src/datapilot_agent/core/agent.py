from abc import ABC, abstractmethod


class Agent(ABC):
    def send(self, recipient, request):
        return recipient.receive(request)

    @abstractmethod
    def receive(self, request):
        ...
