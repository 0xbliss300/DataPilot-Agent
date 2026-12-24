"""不可变请求上下文，冻结单次请求的模型、模板、策略与预算限制。"""
from dataclasses import dataclass
import math
from time import monotonic


@dataclass(frozen=True)
class AgentContext:
    conv_id: str
    request_id: str
    model_version: str
    max_attempts: int = 1
    source: str = "mock"
    snapshot_id: str = "demo-v1"
    permission_version: str = "orders-refunds-v1"
    provider: str = ""
    dialect: str = "sqlite"
    prompt_version: str = "sql-v1"
    strategy: str = "F"
    risk_threshold: float = 0.5
    sql_timeout: float = 2.0
    max_rows: int = 100
    llm_timeout: float = 60.0
    deadline: float | None = None

    def __post_init__(self):
        if not self.provider:
            object.__setattr__(self, "provider", self.source)
        if not 1 <= self.max_attempts <= 3:
            raise ValueError("生成预算必须在 1 到 3 之间")
        if self.dialect != "sqlite":
            raise ValueError("当前仅支持 sqlite 方言")
        if not isinstance(self.prompt_version, str) or not self.prompt_version.strip():
            raise ValueError("prompt_version 不能为空")
        if self.strategy not in ("F", "H", "I"):
            raise ValueError("策略须为 F、H 或 I")
        if not (0 <= self.risk_threshold <= 1 and math.isfinite(self.risk_threshold)):
            raise ValueError("风险阈值须在 [0, 1] 之间")
        if not (0 < self.sql_timeout <= 60 and math.isfinite(self.sql_timeout)):
            raise ValueError("SQL 超时必须为有限正数")
        if type(self.max_rows) is not int or not 1 <= self.max_rows <= 1000:
            raise ValueError("最大行数必须为正整数")
        if not (0 < self.llm_timeout <= 600 and math.isfinite(self.llm_timeout)):
            raise ValueError("模型超时必须为有限正数")
        if self.deadline is not None and not math.isfinite(self.deadline):
            raise ValueError("截止时间必须为有限时间戳")

    def remaining_seconds(self, now: float | None = None) -> float | None:
        """返回请求剩余时间（秒）；未设置总截止时间时返回 None。"""
        if self.deadline is None:
            return None
        current = monotonic() if now is None else now
        return self.deadline - current

    def stage_timeout(self, cap: float, now: float | None = None) -> float:
        """取阶段上限与请求剩余时间的较小值；预算耗尽时抛出 TimeoutError。"""
        if not (cap > 0 and math.isfinite(cap)):
            raise ValueError("阶段超时上限必须为有限正数")
        remaining = self.remaining_seconds(now)
        if remaining is None:
            return cap
        if remaining <= 0:
            raise TimeoutError("请求总时间预算已耗尽")
        return min(cap, remaining)
