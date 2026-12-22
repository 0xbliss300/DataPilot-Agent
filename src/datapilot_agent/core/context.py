from dataclasses import dataclass


@dataclass(frozen=True)
class AgentContext:
    conv_id: str
    request_id: str
    model_version: str
    max_attempts: int = 1
    source: str = "mock"
