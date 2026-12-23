from dataclasses import dataclass, field


@dataclass
class RunState:
    """每次请求独享，计数包含失败的调用，不包含缓存命中。"""
    attempt: int = 0
    llm_calls: int = 0
    sql_executions: int = 0
    cache_hits: int = 0
    stop_reason: str = ""
    monthly_source: str = ""
    seen_failures: set[tuple[str, str]] = field(default_factory=set, repr=False)
