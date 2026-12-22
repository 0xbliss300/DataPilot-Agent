"""Data contracts aligned with DataPilot-RL contracts/v1."""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class GenerateSQLRequest:
    """Request payload sent to POST /v1/sql/generate."""

    request_id: str
    model_version: str
    dialect: str
    question: str
    schema: List[str]
    rules: List[str] = field(default_factory=list)
    attempt: int = 1
    feedback: Optional[Dict[str, Any]] = None


@dataclass
class GenerateSQLResponse:
    """Response payload returned by the SQL generation service."""

    request_id: str
    model_version: str
    sql: str
    finish_reason: str = "stop"
    source: str = "mock"
