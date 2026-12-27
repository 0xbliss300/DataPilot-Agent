"""可装配的同步智能体。每个实例绑定一个请求，流程负责业务步骤。"""
from abc import abstractmethod
from copy import deepcopy
from threading import Lock
from time import monotonic

from .agent import Agent, RequestT, ReplyT, exclusive_run
from .agent_runtime import AgentRuntime
from .agent_types import AgentBindings, AgentLifecycle, request_key
from .context import AgentContext
from .errors import AgentBindingError, AgentLifecycleError, ContractViolationError
from .message import AgentReviewInfo
from .middleware import MiddlewarePipeline, ModelContractGuard
from .workflow import AgentWorkflow, SingleActionWorkflow
from ..action.base import Action
from ..memory import AgentMemory


_UNCLAIMED = object()


class ConversableAgent(Agent[RequestT, ReplyT]):
    bindings: AgentBindings
    workflow: AgentWorkflow
    lifecycle = AgentLifecycle.NEW
    requires_model = False
    trace_name = "ConversableAgent"
    request_type = input_type = output_type = None
    response_type = None

    context = property(lambda self: self.bindings.context)
    memory = property(lambda self: self.bindings.memory)
    client = property(lambda self: self.bindings.client)
    action = property(lambda self: self.bindings.action)
    pipeline = property(lambda self: self.bindings.pipeline)
    middleware = property(lambda self: self.pipeline.middlewares)

    def bind(self, context, memory, client=None, action=None, *middleware, clock=monotonic):
        """绑定可信的请求依赖，不在装配时调用模型和资源。"""
        if self.lifecycle != AgentLifecycle.NEW:
            raise AgentLifecycleError("智能体已经绑定，请为新请求创建新实例")
        if not isinstance(context, AgentContext) or not isinstance(memory, AgentMemory) or not callable(clock):
            raise AgentBindingError("缺少有效的上下文、记忆或时钟")
        pipeline = self.create_pipeline(middleware, clock)
        bindings = AgentBindings(context, memory, client, action, pipeline, clock)
        self.bindings = self.prepare_bindings(bindings)
        self._run_lock = Lock()
        self._request_key = _UNCLAIMED
        self.lifecycle = AgentLifecycle.BOUND
        return self

    def prepare_bindings(self, bindings: AgentBindings) -> AgentBindings:
        """在发布绑定前装配角色私有依赖。"""
        return bindings

    def create_pipeline(self, middleware, clock):
        """单动作流程不需要循环守卫。模型角色额外核对生成契约。"""
        return MiddlewarePipeline.with_defaults(
            middleware, clock=clock, include_loop=False, max_tool_calls=1,
            contract_guard=ModelContractGuard if self.requires_model else None,
        )

    def validate_bindings(self):
        """具体角色在此补充自身的依赖约束。"""
        if (not isinstance(self.action, Action) or not callable(self.action.run)
                or type(self.action.name) is not str or not self.action.name.strip()):
            raise AgentBindingError("缺少有效的动作")
        if self.requires_model and not callable(getattr(self.client, "generate", None)):
            raise AgentBindingError("模型角色需要可调用的客户端")

    def create_workflow(self):
        return SingleActionWorkflow(self)

    def build(self):
        """仅在依赖验证通过后发布流程。重复构建返回同一个实例。"""
        if self.lifecycle == AgentLifecycle.NEW:
            raise AgentLifecycleError("请先绑定依赖，运行期间不能重新构建")
        with exclusive_run(self._run_lock):
            if self.lifecycle == AgentLifecycle.BUILT:
                return self
            self.validate_bindings()
            workflow = self.create_workflow()
            if not callable(getattr(workflow, "run", None)):
                raise AgentBindingError("执行流程必须提供 run 方法")
            self.workflow = workflow
            self.lifecycle = AgentLifecycle.BUILT
        return self

    def receive(self, request: RequestT) -> ReplyT:
        return self.generate_reply(request)

    def prepare_run(self):
        """按需初始化请求级状态，调用时已经进入运行态。"""

    def request_key(self, request: RequestT):
        """角色可为自定义结构提供独立、可稳定比较的请求键。"""
        return request_key(request)

    def generate_reply(self, request: RequestT) -> ReplyT:
        """统一入口拒绝同实例重入，异常退出后恢复已构建状态。"""
        if self.lifecycle == AgentLifecycle.NEW:
            raise AgentLifecycleError("智能体尚未构建，请先完成 bind().build()")
        with exclusive_run(self._run_lock):
            if self.lifecycle != AgentLifecycle.BUILT:
                raise AgentLifecycleError("智能体尚未构建，请先完成 bind().build()")
            if self.request_type is not None and type(request) is not self.request_type:
                raise TypeError("请求类型与角色不符")
            # 执行与认领使用同一份请求视图，调用方的嵌套参数可以独立修改。
            request = deepcopy(request)
            if getattr(request, "request_id", self.context.request_id) != self.context.request_id:
                raise AgentBindingError("请求编号与已绑定的上下文不一致")
            if self.requires_model and getattr(request, "model_version", None) != self.context.model_version:
                raise ContractViolationError("INVALID_INPUT")
            key = self.request_key(request)
            if self._request_key is not _UNCLAIMED and self._request_key != key:
                raise AgentBindingError("智能体已绑定不同的请求内容")
            self._request_key = key
            self.lifecycle = AgentLifecycle.RUNNING
            try:
                self.prepare_run()
                return self.workflow.run(request)
            finally:
                self.lifecycle = AgentLifecycle.BUILT

    def thinking(self, request, *, timeout):
        """模型角色显式传递剩余超时秒数。规则角色跳过此阶段。"""
        return self.client.generate(request, timeout=timeout)

    @abstractmethod
    def act(self, response, *, runtime: AgentRuntime):
        """将本轮输入转换为已注册动作的参数，返回受控执行结果。"""

    def review(self, output):
        return AgentReviewInfo(True)

    def finalize(self, output):
        """默认保留完整动作结果，业务角色可按需转换成功回复。"""
        return output
