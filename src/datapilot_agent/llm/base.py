"""模型输入输出由业务声明，保留固定回放客户端的旧接口。"""
from typing import Protocol, TypeVar
from .contracts import GenerateSQLRequest, GenerateSQLResponse

InputT = TypeVar("InputT", contravariant=True)
ResponseT = TypeVar("ResponseT", covariant=True)


class ModelClient(Protocol[InputT, ResponseT]):
    def generate(self, request: InputT, *, timeout: float) -> ResponseT: ...


class BaseLLMClient(Protocol):
    def generate(self, request: GenerateSQLRequest) -> GenerateSQLResponse: ...
