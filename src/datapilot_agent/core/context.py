from dataclasses import dataclass


@dataclass(frozen=True)
class AgentContext:
    conv_id: str
    request_id: str
    model_version: str
    max_attempts: int = 1
    source: str = "mock"
    snapshot_id: str = "demo-v1"
    permission_version: str = "orders-refunds-v1"
