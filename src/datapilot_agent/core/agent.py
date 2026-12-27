"""同步消息转发。发送方只依赖接收方的请求与回复协议。"""
from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Generic, TypeVar

from .errors import AgentLifecycleError

RequestT = TypeVar("RequestT")
ReplyT = TypeVar("ReplyT")
MessageT = TypeVar("MessageT")
ResultT = TypeVar("ResultT")


@contextmanager
def exclusive_run(lock):
    """拒绝同实例重入，保证本轮异常结束后也能释放入口。"""
    if not lock.acquire(blocking=False):
        raise AgentLifecycleError("智能体正在运行，请等待本轮结束")
    try:
        yield
    finally:
        lock.release()


class Agent(ABC, Generic[RequestT, ReplyT]):
    def send(self, recipient: "Agent[MessageT, ResultT]", request: MessageT) -> ResultT:
        """转交一次请求，保留接收方的返回值与异常。"""
        return recipient.receive(request)

    @abstractmethod
    def receive(self, request: RequestT) -> ReplyT:
        ...
