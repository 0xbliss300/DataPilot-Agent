from typing import Protocol
from .contracts import GenerateSQLRequest, GenerateSQLResponse


class BaseLLMClient(Protocol):
    def generate(self, request: GenerateSQLRequest) -> GenerateSQLResponse: ...
