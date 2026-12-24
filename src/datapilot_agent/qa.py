"""单题与交互会话共用的请求装配入口。"""
from time import monotonic
from uuid import uuid4

from .action.render_action import RenderAction
from .action.sql_action import SQLAction
from .agents.sql_analyst import SQLAnalystAgent
from .agents.user_proxy import UserProxyAgent
from .core.context import AgentContext
from .core.middleware import BudgetGuardMiddleware, TracingMiddleware
from .llm.contracts import GenerateSQLRequest
from .memory.session_memory import AgentMemory
from .resource.schema import SchemaResource
from .tracer.tracer import Tracer
from .verification.policy import Policy


class ChatSession:
    """一个交互窗口持有一个实例。不同用户不可共用实例。"""

    def __init__(
        self,
        client,
        resource,
        *,
        max_attempts=2,
        policy=None,
        request_timeout=None,
        llm_timeout=60.0,
        prompt_version=None,
        clock=None,
    ):
        if not 1 <= max_attempts <= 3:
            raise ValueError("生成预算必须在 1 到 3 之间")
        self.client, self.resource = client, resource
        self.policy = policy or Policy()
        self.max_attempts = max_attempts
        self.request_timeout = request_timeout
        self.llm_timeout = llm_timeout
        self.prompt_version = prompt_version or getattr(client, "prompt_version", "sql-v1")
        self.clock = clock or monotonic
        self.tracer = Tracer(client.provider, clock=clock)
        self.reset()

    def reset(self):
        """重置业务主题和消息，保留已脱敏的追踪记录。"""
        self.conv_id = uuid4().hex
        self.memory = AgentMemory()
        self.last_state = None

    def settings(self):
        """只展示启用的运行限制，不输出地址或密钥。"""
        return (f"provider={self.client.provider} max_attempts={self.max_attempts} "
                f"sql_timeout={self.resource.timeout_seconds}s max_rows={self.resource.max_rows}")

    def ask(self, question, *, observer=None, turn_cache=None, emit=None, item_id=None, deadline=None):
        """每题分配新的请求编号。失败抛出 ValueError、RuntimeError 或 TimeoutError。"""
        request = GenerateSQLRequest(
            uuid4().hex, self.client.model, "sqlite", question,
            SchemaResource.tables(), list(SchemaResource.rules),
        )
        return self.submit(
            request,
            observer=observer,
            turn_cache=turn_cache,
            emit=emit,
            item_id=item_id,
            deadline=deadline,
        )

    def submit(self, request, labels=None, *, observer=None, turn_cache=None, emit=None, item_id=None, deadline=None):
        """执行已装配请求。固定演示沿用契约样例中的 request_id。"""
        effective_deadline = deadline
        if effective_deadline is None and self.request_timeout is not None:
            effective_deadline = self.clock() + self.request_timeout
        context = AgentContext(
            self.conv_id,
            request.request_id,
            self.client.model,
            self.max_attempts,
            self.client.provider,
            provider=self.client.provider,
            dialect=request.dialect,
            prompt_version=self.prompt_version,
            strategy=self.policy.strategy,
            risk_threshold=self.policy.threshold,
            sql_timeout=getattr(self.resource, "timeout_seconds", 2.0),
            max_rows=getattr(self.resource, "max_rows", 100),
            llm_timeout=self.llm_timeout,
            deadline=effective_deadline,
        )
        agent = SQLAnalystAgent().bind(
            context,
            self.memory,
            self.client,
            SQLAction(self.resource, self.memory, observer, turn_cache),
            RenderAction(labels),
            BudgetGuardMiddleware(clock=self.clock),
            TracingMiddleware(self.tracer),
        ).build()
        agent.team.clock = self.clock
        agent.team.emit = emit
        agent.team.policy = self.policy
        agent.team.item_id = request.request_id if item_id is None else item_id
        try:
            return UserProxyAgent(agent).receive(request).content
        finally:
            self.last_state = agent.team.state
            self.memory.release(context)


def ask(question, client, resource):
    """兼容单题调用，每次创建独立会话。"""
    return ChatSession(client, resource).ask(question)
