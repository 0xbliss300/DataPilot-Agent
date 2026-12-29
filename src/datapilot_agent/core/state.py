"""单次请求可变运行状态。严禁跨题复用。"""
from dataclasses import dataclass, field
from ..memory.types import BusinessState
from ..verification.semantic_spec import SemanticSpec
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..verification.sql_analysis import Analysis
    from ..resource.types import QueryResult
from ..resource.stats import ResourceStats
from ..action.results import ReviewDecision


@dataclass
class RunState:
    """每次请求独享，计数包含失败的调用，不包含缓存命中。"""
    stage: str = "RECEIVED"
    attempt: int = 0
    candidate_id: str = ""
    llm_calls: int = 0
    sql_executions: int = 0
    probe_calls: int = 0
    decision: ReviewDecision | None = None
    feedback: dict | None = None
    risk_tags: tuple[str, ...] = ()
    cache_hits: int = 0
    stop_reason: str = ""
    monthly_source: str = ""
    display_result: "QueryResult | None" = None
    display_values: tuple = ()
    verified_product: bool = False
    steps: tuple = ()
    plan_summary: str = ""
    main_calls: int = 0
    evidence_verified: bool = False
    semantic_spec: SemanticSpec | None = None
    analysis: "Analysis | None" = None
    semantic_status: str = ""
    business_state: BusinessState | None = None
    # 团队运行期间引用执行记忆中的本请求集合，由循环熔断中间件写入。
    seen_failures: set[tuple[str, str]] = field(default_factory=set, repr=False)

    resource_stats: dict[str, ResourceStats] = field(default_factory=dict)

    @property
    def probe_executions(self) -> int:
        return self.probe_calls
