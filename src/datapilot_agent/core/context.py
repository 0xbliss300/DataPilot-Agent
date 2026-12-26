"""不可变请求上下文。旧构造参数只在入口转换一次，运行时由冻结配置提供属性。"""
from dataclasses import asdict, dataclass, replace
from datetime import date
from uuid import uuid4

from ..memory.temporal import business_zone
from .budget import TimeBudget
from .config import ExecutionConfig, ModelConfig, VerificationConfig


@dataclass(frozen=True, init=False)
class AgentContext:
    conv_id: str
    request_id: str
    root_request_id: str
    parent_request_id: str | None
    agent_name: str
    model: ModelConfig
    execution: ExecutionConfig
    verification: VerificationConfig
    budget: TimeBudget
    source: str
    snapshot_id: str
    permission_version: str
    reference_date: date | None
    timezone: str

    def __init__(
        self, conv_id, request_id, model_version=None, max_attempts=None, source=None,
        snapshot_id="demo-v1", permission_version="orders-refunds-v1", provider=None,
        dialect=None, prompt_version=None, strategy=None, risk_threshold=None,
        sql_timeout=None, max_rows=None, llm_timeout=None, deadline=None, *,
        root_request_id=None, parent_request_id=None, agent_name="sql_analyst",
        model=None, execution=None, verification=None, budget=None, reference_date=None, timezone="Asia/Shanghai",
    ):
        # 拒绝同时提供两套配置，防止旧限制被新配置静默覆盖。
        if model is not None and any(x is not None for x in (model_version, provider, prompt_version, llm_timeout)):
            raise ValueError("模型配置重复")
        if execution is not None and any(x is not None for x in (dialect, max_attempts, sql_timeout, max_rows)):
            raise ValueError("执行配置重复")
        if verification is not None and (strategy is not None or risk_threshold is not None):
            raise ValueError("复查配置重复")
        if budget is not None and deadline is not None:
            raise ValueError("时间预算重复")
        if model is None:
            model = ModelConfig(provider or source or "mock", model_version,
                                "sql-v1" if prompt_version is None else prompt_version,
                                60.0 if llm_timeout is None else llm_timeout)
        if execution is None:
            # 旧的直接构造默认只允许首次生成。在线入口显式传 ExecutionConfig。
            execution = ExecutionConfig(
                "sqlite" if dialect is None else dialect, 1 if max_attempts is None else max_attempts,
                2.0 if sql_timeout is None else sql_timeout, 100 if max_rows is None else max_rows,
            )
        if verification is None:
            verification = VerificationConfig("F" if strategy is None else strategy,
                                              .5 if risk_threshold is None else risk_threshold)
        if budget is None:
            budget = TimeBudget.create(deadline=deadline)
        for obj, kind in ((model, ModelConfig), (execution, ExecutionConfig),
                          (verification, VerificationConfig), (budget, TimeBudget)):
            if not isinstance(obj, kind):
                raise ValueError(f"需要 {kind.__name__}")
        root_request_id = request_id if root_request_id is None else root_request_id
        source = model.provider if source is None else source
        for key, value in dict(conv_id=conv_id, request_id=request_id, root_request_id=root_request_id,
                               agent_name=agent_name, source=source, snapshot_id=snapshot_id,
                               permission_version=permission_version, timezone=timezone).items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} 不能为空")
            object.__setattr__(self, key, value)
        if parent_request_id is not None and (not isinstance(parent_request_id, str) or not parent_request_id.strip()):
            raise ValueError("parent_request_id 不能为空")
        if reference_date is not None and not isinstance(reference_date, date):
            raise ValueError("参考日期必须为 date")
        business_zone(timezone)
        object.__setattr__(self, "reference_date", reference_date)
        object.__setattr__(self, "parent_request_id", parent_request_id)
        object.__setattr__(self, "model", model)
        object.__setattr__(self, "execution", execution)
        object.__setattr__(self, "verification", verification)
        object.__setattr__(self, "budget", budget)

    provider = property(lambda self: self.model.provider)
    model_version = property(lambda self: self.model.model_version)
    prompt_version = property(lambda self: self.model.prompt_version)
    llm_timeout = property(lambda self: self.model.timeout_seconds)
    dialect = property(lambda self: self.execution.dialect)
    max_attempts = property(lambda self: self.execution.max_attempts)
    sql_timeout = property(lambda self: self.execution.sql_timeout)
    max_rows = property(lambda self: self.execution.max_rows)
    read_only = property(lambda self: self.execution.read_only)
    strategy = property(lambda self: self.verification.strategy)
    risk_threshold = property(lambda self: self.verification.risk_threshold)
    deadline = property(lambda self: self.budget.deadline)

    def remaining_seconds(self, now=None):
        """返回剩余秒数，未限制时返回 None。"""
        return self.budget.remaining_seconds(now)

    def stage_timeout(self, cap, now=None):
        """返回阶段可用秒数，预算耗尽时抛 TimeoutError。"""
        return self.budget.stage_timeout(cap, now)

    def child(self, agent_name, *, request_id=None, model=None, execution=None, deadline=None):
        """派生角色请求，复用根预算和授权。放宽限制或同角色换模型抛 ValueError。"""
        model = self.model if model is None else model
        execution = self.execution if execution is None else execution
        if agent_name == self.agent_name and model != self.model:
            raise ValueError("同一角色不可切换模型或模板")
        if (model.timeout_seconds > self.llm_timeout or execution.max_attempts > self.max_attempts
                or execution.sql_timeout > self.sql_timeout or execution.max_rows > self.max_rows):
            raise ValueError("子请求不可放宽执行限制")
        budget = self.budget
        if deadline is not None:
            budget = replace(budget, deadline=deadline)
            if self.deadline is not None and deadline > self.deadline:
                raise ValueError("子请求不可延长截止时间")
        child_id = uuid4().hex if request_id is None else request_id
        if child_id in (self.request_id, self.root_request_id):
            raise ValueError("子请求需要独立编号")
        return replace(self, request_id=child_id, parent_request_id=self.request_id,
                       agent_name=agent_name, source=model.provider, model=model, execution=execution, budget=budget)

    def trace_fields(self):
        """只导出请求关系、版本和有效配置，不包含连接参数或凭据。"""
        return dict(conv_id=self.conv_id, source=self.source,
                    root_request_id=self.root_request_id, parent_request_id=self.parent_request_id,
                    agent_name=self.agent_name, snapshot_id=self.snapshot_id,
                    permission_version=self.permission_version, provider=self.provider,
                    model_version=self.model_version, prompt_version=self.prompt_version,
                    llm_timeout=self.llm_timeout, deadline=self.deadline,
                    **asdict(self.execution), **asdict(self.verification))
