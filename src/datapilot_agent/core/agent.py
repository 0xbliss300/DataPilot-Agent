"""同步消息转发。发送方只依赖接收方的请求与回复协议。"""
from abc import ABC, abstractmethod
from typing import Generic, TypeVar

RequestT = TypeVar("RequestT")
ReplyT = TypeVar("ReplyT")
MessageT = TypeVar("MessageT")
ResultT = TypeVar("ResultT")


class Agent(ABC, Generic[RequestT, ReplyT]):
    def send(self, recipient: "Agent[MessageT, ResultT]", request: MessageT) -> ResultT:
        """转交一次请求，保留接收方的返回值与异常。"""
        return recipient.receive(request)

    @abstractmethod
    def receive(self, request: RequestT) -> ReplyT:
        ...
