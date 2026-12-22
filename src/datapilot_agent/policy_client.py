"""Generation client selection for the offline demo."""
from .llm.base import BaseLLMClient
from .llm.mock_client import MockLLMClient


def policy_client(source: str) -> BaseLLMClient:
    if source != "mock":
        raise ValueError("MODEL_UNAVAILABLE")
    return MockLLMClient()
