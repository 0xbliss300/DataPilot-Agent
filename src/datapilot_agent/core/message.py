from dataclasses import dataclass


@dataclass(frozen=True)
class AgentReviewInfo:
    approved: bool
    code: str = ""


@dataclass(frozen=True)
class AgentMessage:
    sender: str
    content: str
    review: AgentReviewInfo | None = None
