"""单题与交互会话共用的请求装配入口。"""
from dataclasses import replace
from datetime import datetime
import os
from time import monotonic
from uuid import uuid4

from .action import ToolAction, ToolInput
from .agents.date_agent import ToolAgent
from .core.team import SQLWorkflowConfig, _reuse_clarification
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
from .resource.versions import permission_version, version_label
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
        self._resource_scope = uuid4().hex
        self._version_resource = self.resource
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
        TimeBudget.validate_timeout(request_timeout)
        self._request_timeout = request_timeout
        prompt_version = getattr(client, "prompt_version", "sql-v1") if prompt_version is None else prompt_version
        if getattr(client, "prompt_version", prompt_version) != prompt_version:
            raise ValueError("配置与 SQL 客户端提示版本不一致")
        self._model = ModelConfig(
            client.provider, client.model, prompt_version, 60.0 if llm_timeout is None else llm_timeout,
        )
        sql_timeout = getattr(resource, "timeout_seconds", 2.0)
        max_rows = getattr(resource, "max_rows", 100)
        self._execution = ExecutionConfig(
            max_attempts=2 if max_attempts is None else max_attempts,
            sql_timeout=min(config.execution.sql_timeout, sql_timeout) if config else sql_timeout,
            max_rows=min(config.execution.max_rows, max_rows) if config else max_rows,
        )
        self.clock = clock or monotonic
        self.tracer = Tracer(client.provider, clock=self.clock)
        self.reset()

    # 旧的公开读属性映射到同一份生效配置，避免属性赋值造成两套限制。
    model = property(lambda self: self._model)
    execution = property(lambda self: self._execution)
    request_timeout = property(lambda self: self._request_timeout)
    max_attempts = property(lambda self: self.execution.max_attempts)
    llm_timeout = property(lambda self: self.model.timeout_seconds)
    prompt_version = property(lambda self: self.model.prompt_version)

    def reset(self):
        """重置业务主题和消息，保留已脱敏的追踪记录。"""
        self.conv_id = uuid4().hex
        self.memory = AgentMemory()
        self.last_state = None

    def settings(self):
        """只展示启用的运行限制，不输出地址或密钥。"""
        return (f"provider={self.model.provider} max_attempts={self.max_attempts} "
                f"sql_timeout={self.execution.sql_timeout}s max_rows={self.execution.max_rows}")

    def _context_versions(self):
        if self.resource is not self._version_resource:
            self._version_resource = self.resource
            self._resource_scope = uuid4().hex
        snapshot = getattr(self.resource, "context_snapshot_id", None)
        # 不识别的资源即使沿用相同注册名称，也不能与其他会话共享快照标签。
        data_id = snapshot() if callable(snapshot) else self._resource_scope
        return (version_label("snapshot", data_id, self.schema.info.version),
                permission_version(self.resource, self.schema, self.probe_resource, self.tools,
                                   self.execution, self._resource_scope))

    def root_context(self, *, request_id=None, deadline=None, model=None, agent_name="sql_analyst",
                     request_timeout=None, clock=None, budget=None, reference_date=None, timezone=None):
        """按单调时钟建立一轮快照。显式绝对截止时间只能缩短本轮预算。"""
        TimeBudget.validate_timeout(request_timeout)
        timeout = self.request_timeout if request_timeout is None else request_timeout
        if self.request_timeout is not None and timeout is not None:
            timeout = min(self.request_timeout, timeout)
        model = self.model if model is None else model
        if not isinstance(model, ModelConfig):
            raise ValueError("请求需要 ModelConfig")
        model.require_within(self.model, allow_identity_change=agent_name != "sql_analyst")
        now = (clock or self.clock)()
        if budget is None:
            budget = TimeBudget.create(timeout, now=now, deadline=deadline)
        elif deadline is not None or not isinstance(budget, TimeBudget):
            raise ValueError("传入的总预算与会话限制冲突")
        else:
            budget.require_within(timeout, now=now)
        # 用户提问跨越零点时，所有子任务依旧使用入场时的同一个自然日。
        timezone = self.timezone if timezone is None else timezone
        reference_date = self.reference_date if reference_date is None else reference_date
        if reference_date is None:
            reference_date = datetime.now(business_zone(timezone)).date()
        if agent_name == "tool":
            # 独立工具只绑定本地注册表，其标签不能通过 SQL 会话的版本校验。
            snapshot_id = version_label("tool-snapshot", self.tools.info.name, self.tools.info.version)
            permissions = version_label("tool-perm", snapshot_id, sorted(self.tools.list_tools()))
        else:
            snapshot_id, permissions = self._context_versions()
        return AgentContext(
            self.conv_id, uuid4().hex if request_id is None else request_id,
            model=model, execution=self.execution, verification=self.policy.config,
            budget=budget,
            agent_name=agent_name,
            snapshot_id=snapshot_id, permission_version=permissions,
            reference_date=reference_date, timezone=timezone,
        )

    def invoke_tool(self, name, arguments, *, deadline=None):
        """独立本地工具请求，返回 ActionOutput[ToolResult]，不调用模型或业务库。"""
        context = self.root_context(agent_name="tool", deadline=deadline)
        agent = ToolAgent().bind(context, self.memory, None, ToolAction(self.tools),
                                 TracingMiddleware(self.tracer), clock=self.clock).build()
        try:
            return agent.receive(ToolInput(name, arguments))
        finally:
            self.last_state = agent.state

    def _reuse_clarification(self, context, question, output):
        """将主代理已经授权的解析结果仅交给对应的直接 SQL 请求。"""
        return _reuse_clarification(self.memory, context, question, output)

    def ask(self, question, *, observer=None, turn_cache=None, emit=None, item_id=None,
            deadline=None, context=None, clock=None):
        """每题分配新的请求编号。失败抛出 ValueError、RuntimeError 或 TimeoutError。"""
        if context is None:
            context = self.root_context(deadline=deadline, clock=clock)
        elif not isinstance(context, AgentContext):
            raise ValueError("请求需要 AgentContext")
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
        # 进入流程前还没有运行状态，先拒绝错误类型，避免清理阶段掩盖异常。
        if type(request) is not GenerateSQLRequest:
            raise TypeError("请求必须是 GenerateSQLRequest")
        clock = clock or self.clock
        if context is None:
            context = self.root_context(request_id=request.request_id, deadline=deadline, clock=clock)
        elif not isinstance(context, AgentContext):
            raise ValueError("请求需要 AgentContext")
        if (request.request_id != context.request_id or request.dialect != context.dialect
                or request.model_version != context.model_version):
            raise ValueError("请求与上下文不一致")
        if context.conv_id != self.conv_id or context.agent_name != "sql_analyst":
            raise ValueError("请求上下文与会话或角色不一致")
        if (context.snapshot_id, context.permission_version) != self._context_versions():
            raise ValueError("请求上下文与资源快照或授权版本不一致")
        context.model.require_within(self.model)
        context.execution.require_within(self.execution)
        if context.verification != self.policy.config:
            raise ValueError("上下文与会话配置不一致")
        context.budget.require_within(self.request_timeout, now=clock(), deadline=deadline)
        if self.schema.columns != SchemaResource.columns and (
                request.schema != self.schema.tables() or request.rules != self.schema.prompt_rules(context.prompt_version)):
            raise ValueError("请求包含未授权的元数据")
        action = SQLAction(self.resource, self.memory, observer,
                           None if turn_cache is self.memory.results else turn_cache)
        scoped_execution = self.memory.scoped_execution(context, action.execution)
        if scoped_execution is not None:
            action.execution = scoped_execution
        agent = SQLAnalystAgent().bind(
            context,
            self.memory,
            self.client,
            action,
            RenderAction(labels),
            BudgetGuardMiddleware(clock=clock),
            TracingMiddleware(self.tracer),
            PermissionGuardMiddleware(policy=getattr(self.resource, "policy", None)),
            workflow_config=SQLWorkflowConfig(
                clock=clock, emit=emit, policy=self.policy, probe_resource=self.probe_resource,
                item_id=request.request_id if item_id is None else item_id,
                release_execution=scoped_execution is None,
            ),
        ).build()
        try:
            return UserProxyAgent(agent).receive(request).content
        finally:
            self.last_state = agent.state


def ask(question, client, resource):
    """兼容单题调用，每次创建独立会话。"""
    return ChatSession(client, resource).ask(question)
