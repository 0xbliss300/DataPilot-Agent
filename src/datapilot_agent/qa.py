"""单题与交互会话共用的请求装配入口。"""
from dataclasses import replace
from datetime import datetime
import os
from time import monotonic
from uuid import uuid4

from .action import ActionExecutor, ToolAction, ToolInput, ToolResult
from .core.state import RunState
from .core.middleware import MiddlewarePipeline
from .action.render_action import RenderAction
from .action.sql_action import SQLAction
from .agents.sql_analyst import SQLAnalystAgent
from .agents.user_proxy import UserProxyAgent
from .core.budget import TimeBudget
from .core.config import ExecutionConfig, ModelConfig, load_config
from .core.context import AgentContext
from .core.middleware import BudgetGuardMiddleware, TracingMiddleware, PermissionGuardMiddleware
from .llm.contracts import GenerateSQLRequest
from .memory.session_memory import AgentMemory
from .memory.temporal import business_zone
from .resource.schema import SchemaResource
from .resource import ResourceRegistry, ResourceType
from .resource.probe import ProbeResource
from .resource.tool import date_tools
from .tracer.tracer import Tracer
from .verification.policy import Policy


def online_settings(root, **overrides):
    """CLI 和网页共用启动配置。只向模型客户端传递服务凭据。"""
    from dotenv import dotenv_values
    from .llm.chat import ChatClient

    path = root / ".env"
    env = {**dotenv_values(path, interpolate=False), **os.environ}
    yaml_path = root / "configs/default.yaml"
    config = load_config(yaml_path if yaml_path.exists() else None, env=env, **overrides)
    client = ChatClient.from_env(path, provider=config.model.provider, model=config.model.model_version)
    # 未选在线服务时，旧入口可由调用方注入离线客户端，沿用其声明的身份。
    if config.model.provider == "mock":
        model = ModelConfig(client.provider, client.model, getattr(client, "prompt_version", "sql-v1"),
                            config.model.timeout_seconds)
        config = replace(config, model=model)
    if getattr(client, "prompt_version", config.model.prompt_version) != config.model.prompt_version:
        raise ValueError("配置的提示版本与 SQL 客户端不一致")
    return client, config


class ChatSession:
    """一个交互窗口持有一个实例。不同用户不可共用实例。"""

    def __init__(
        self,
        client,
        resource,
        *,
        max_attempts=None,
        config=None,
        policy=None,
        request_timeout=None,
        llm_timeout=None,
        prompt_version=None,
        clock=None,
        reference_date=None,
        timezone="Asia/Shanghai",
    ):
        self.reference_date = reference_date
        business_zone(timezone)
        self.timezone = timezone
        self.client = client
        # 注册表不交给角色。业务查询、合成验证和本地工具分别注入。
        registry = ResourceRegistry()
        resource_policy = getattr(resource, "policy", None)
        registry.register(resource)
        registry.register(getattr(resource, "schema", SchemaResource()))
        registry.register(ProbeResource(resource_policy))
        registry.register(date_tools(resource_policy))
        registry.freeze()
        analyst = registry.create_pack({resource.info.name, "sales_schema"})
        verifier = registry.create_pack({"probe_db"})
        tools = registry.create_pack({"date_tools"})
        self.resource = analyst.get(resource.info.name, ResourceType.SQL)
        self.schema = analyst.get("sales_schema", ResourceType.SCHEMA)
        self.probe_resource = verifier.get("probe_db", ResourceType.PROBE)
        self.tools = tools.get("date_tools", ResourceType.TOOL)
        if config is not None:
            if (client.provider, client.model) != (config.model.provider, config.model.model_version):
                raise ValueError("配置与 SQL 客户端模型不一致")
            if request_timeout is None:
                request_timeout = config.request_timeout
            if max_attempts is None:
                max_attempts = config.execution.max_attempts
            if llm_timeout is None:
                llm_timeout = config.model.timeout_seconds
            if prompt_version is None:
                prompt_version = config.model.prompt_version
            if policy is None:
                policy = Policy(config=config.verification)
        self.policy = policy or Policy()
        self.max_attempts = 2 if max_attempts is None else max_attempts
        self.request_timeout = request_timeout
        self.llm_timeout = 60.0 if llm_timeout is None else llm_timeout
        self.prompt_version = getattr(client, "prompt_version", "sql-v1") if prompt_version is None else prompt_version
        if getattr(client, "prompt_version", self.prompt_version) != self.prompt_version:
            raise ValueError("配置与 SQL 客户端提示版本不一致")
        self.model = ModelConfig(client.provider, client.model, self.prompt_version, self.llm_timeout)
        sql_timeout = getattr(resource, "timeout_seconds", 2.0)
        max_rows = getattr(resource, "max_rows", 100)
        self.execution = ExecutionConfig(
            max_attempts=self.max_attempts,
            sql_timeout=min(config.execution.sql_timeout, sql_timeout) if config else sql_timeout,
            max_rows=min(config.execution.max_rows, max_rows) if config else max_rows,
        )
        self.clock = clock or monotonic
        self.tracer = Tracer(client.provider, clock=self.clock)
        self.reset()

    def reset(self):
        """重置业务主题和消息，保留已脱敏的追踪记录。"""
        self.conv_id = uuid4().hex
        self.memory = AgentMemory()
        self.last_state = None

    def settings(self):
        """只展示启用的运行限制，不输出地址或密钥。"""
        return (f"provider={self.client.provider} max_attempts={self.max_attempts} "
                f"sql_timeout={self.execution.sql_timeout}s max_rows={self.execution.max_rows}")

    def root_context(self, *, request_id=None, deadline=None, model=None, agent_name="sql_analyst",
                     request_timeout=None, clock=None, budget=None, reference_date=None, timezone=None):
        """按单调时钟建立一轮快照。显式绝对截止时间只能缩短本轮预算。"""
        timeout = self.request_timeout if request_timeout is None else request_timeout
        if self.request_timeout is not None and timeout is not None:
            timeout = min(self.request_timeout, timeout)
        if budget is None:
            budget = TimeBudget.create(timeout, now=(clock or self.clock)(), deadline=deadline)
        elif (deadline is not None or (timeout is not None and
                                       (budget.deadline is None or budget.deadline > budget.started_at + timeout))):
            raise ValueError("传入的总预算与会话限制冲突")
        # 用户提问跨越零点时，所有子任务依旧使用入场时的同一个自然日。
        timezone = self.timezone if timezone is None else timezone
        reference_date = self.reference_date if reference_date is None else reference_date
        if reference_date is None:
            reference_date = datetime.now(business_zone(timezone)).date()
        return AgentContext(
            self.conv_id, uuid4().hex if request_id is None else request_id,
            model=model or self.model, execution=self.execution, verification=self.policy.config,
            budget=budget,
            agent_name=agent_name,
            reference_date=reference_date, timezone=timezone,
        )

    def invoke_tool(self, name, arguments, *, deadline=None):
        """独立本地工具请求，返回 ActionOutput[ToolResult]，不调用模型或业务库。"""
        context = self.root_context(agent_name="main", deadline=deadline)
        self.last_state = RunState()
        pipeline = MiddlewarePipeline.with_defaults(
            [TracingMiddleware(self.tracer)], clock=self.clock, max_tool_calls=1)
        executor = ActionExecutor(pipeline)

        def span(stage, **meta):
            return pipeline.around(context, stage, **meta)

        action = ToolAction(self.tools, state=self.last_state, span=span, clock=self.clock)
        executor.register(action, ToolInput, ToolResult)
        with span("request", agent="AgentTeam") as root:
            output = executor.execute(context, action, ToolInput(name, arguments))
            root.update(status=output.status.value, error_code=output.error_code,
                        tool_calls=pipeline.get(BudgetGuardMiddleware).tool_calls)
            return output

    def ask(self, question, *, observer=None, turn_cache=None, emit=None, item_id=None,
            deadline=None, context=None, clock=None):
        """每题分配新的请求编号。失败抛出 ValueError、RuntimeError 或 TimeoutError。"""
        context = context or self.root_context(deadline=deadline, clock=clock)
        request = GenerateSQLRequest(
            context.request_id, context.model_version, context.dialect, question,
            self.schema.tables(), self.schema.prompt_rules(context.prompt_version),
        )
        return self.submit(
            request,
            observer=observer,
            turn_cache=turn_cache,
            emit=emit,
            item_id=item_id,
            context=context, deadline=deadline, clock=clock,
        )

    def submit(self, request, labels=None, *, observer=None, turn_cache=None, emit=None, item_id=None,
               deadline=None, context=None, clock=None):
        """执行已装配请求。固定演示沿用契约样例中的 request_id。"""
        self.last_state = None
        clock = clock or self.clock
        context = context or self.root_context(request_id=request.request_id, deadline=deadline, clock=clock)
        if (request.request_id != context.request_id or request.dialect != context.dialect
                or request.model_version != context.model_version):
            raise ValueError("请求与上下文不一致")
        if context.conv_id != self.conv_id or context.agent_name != "sql_analyst":
            raise ValueError("请求上下文与会话或角色不一致")
        if (context.max_attempts > self.execution.max_attempts or context.max_rows > self.execution.max_rows
                or context.sql_timeout > self.execution.sql_timeout or context.llm_timeout > self.llm_timeout
                or context.model_version != self.model.model_version or context.provider != self.model.provider
                or context.prompt_version != self.model.prompt_version
                or context.verification != self.policy.config):
            raise ValueError("上下文与会话配置不一致")
        if self.request_timeout is not None and (context.deadline is None
                or context.deadline > context.budget.started_at + self.request_timeout):
            raise ValueError("上下文超过会话时间预算")
        if deadline is not None and (context.deadline is None or deadline < context.deadline):
            raise ValueError("已装配的请求请先在上下文中收紧截止时间")
        if self.schema.columns != SchemaResource.columns and (
                request.schema != self.schema.tables() or request.rules != self.schema.prompt_rules(context.prompt_version)):
            raise ValueError("请求包含未授权的元数据")
        agent = SQLAnalystAgent().bind(
            context,
            self.memory,
            self.client,
            SQLAction(self.resource, self.memory, observer, turn_cache),
            RenderAction(labels),
            BudgetGuardMiddleware(clock=clock),
            TracingMiddleware(self.tracer),
            PermissionGuardMiddleware(policy=getattr(self.resource, "policy", None)),
        ).build()
        agent.team.probe_resource = self.probe_resource
        agent.team.clock = clock
        agent.team.emit = emit
        agent.team.release_execution = True
        agent.team.policy = self.policy
        agent.team.item_id = request.request_id if item_id is None else item_id
        try:
            return UserProxyAgent(agent).receive(request).content
        finally:
            self.last_state = agent.team.state
            # 独立调用的子上下文没有外层主请求负责回收，只保留活动根下的共享数据。
            if context.parent_request_id is None or not self.tracer.active:
                self.memory.execution.release(context, standalone=True)
                if turn_cache is not None:
                    agent.action.execution.release(context, standalone=True)


def ask(question, client, resource):
    """兼容单题调用，每次创建独立会话。"""
    return ChatSession(client, resource).ask(question)
