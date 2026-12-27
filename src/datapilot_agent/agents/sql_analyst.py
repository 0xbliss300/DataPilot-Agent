"""SQL 角色拥有特定模型协议及查询动作，协作顺序交给 AgentTeam。"""
from copy import copy
from inspect import Parameter, signature

from ..action.payloads import SQLInput
from ..action.render_action import RenderAction
from ..action.sql_action import SQLAction
from ..core.base_agent import ConversableAgent
from ..core.errors import AgentBindingError
from ..core.message import AgentMessage, AgentReviewInfo
from ..core.middleware import MiddlewarePipeline, PermissionGuardMiddleware
from ..core.team import AgentTeam, SQLWorkflowConfig
from ..llm.contracts import GenerateSQLRequest
from ..resource.base import resolve_sql_policy


class SQLAnalystAgent(ConversableAgent[GenerateSQLRequest, AgentMessage]):
    requires_model = True
    request_type = GenerateSQLRequest
    team = property(lambda self: self.workflow)
    state = property(lambda self: self.workflow.state)

    def bind(self, context, memory, client=None, action=None, renderer=None, *middleware, workflow_config=None):
        """保留固定回放的位置参数，正式入口一次性传入编排配置。"""
        config = workflow_config if workflow_config is not None else SQLWorkflowConfig()
        if not isinstance(config, SQLWorkflowConfig):
            raise AgentBindingError("缺少 SQL 流程配置")
        # 旧回放可能分别构造两个 Memory，绑定副本时以本轮会话为准。
        if isinstance(action, SQLAction) and action.memory is not memory:
            if action.execution is not action.memory.execution:
                raise AgentBindingError("不能跨记忆绑定外部查询缓存")
            action = copy(action)
            action.memory = memory
            action.execution = getattr(memory, "execution", None)
        resource_policy = resolve_sql_policy(action.resource) if isinstance(action, SQLAction) else None
        if resource_policy is not None:
            # 直接入口同样检查资源授权，保留调用方已有的更窄限制和钩子。
            guards = []
            for guard in middleware:
                if isinstance(guard, PermissionGuardMiddleware):
                    effective = resource_policy if guard.policy is None else resource_policy.restrict(guard.policy)
                    if effective != guard.policy:
                        guard = copy(guard)
                        guard.policy = effective
                guards.append(guard)
            if not any(isinstance(guard, PermissionGuardMiddleware) for guard in guards):
                guards.append(PermissionGuardMiddleware(policy=resource_policy))
            middleware = guards
        super().bind(context, memory, client, action, *middleware, clock=config.clock)
        self.resource_policy = resource_policy
        self.renderer, self.workflow_config = renderer, config
        return self

    def create_pipeline(self, middleware, clock):
        return MiddlewarePipeline.with_defaults(middleware, clock=clock)

    def validate_bindings(self):
        super().validate_bindings()
        if (not isinstance(self.action, SQLAction) or self.action.memory is not self.memory
                or not callable(getattr(self.action.resource, "execute", None))
                or not isinstance(self.renderer, RenderAction) or not callable(self.renderer.run)
                or self.action.name != "sql" or self.renderer.name != "render"):
            raise AgentBindingError("需要同一记忆绑定的 SQL 查询动作和渲染动作")
        # 固定回放没有网络超时参数，外层仍复查阶段耗时。正式客户端必须接收超时。
        try:
            generate = signature(self.client.generate)
            params = generate.parameters
        except (ValueError, TypeError) as exc:
            raise AgentBindingError("无法识别模型调用协议") from exc
        self._timed = (any(p.kind == Parameter.VAR_KEYWORD for p in params.values())
                       or ("timeout" in params and params["timeout"].kind != Parameter.POSITIONAL_ONLY))

        if not self._timed and getattr(self.client, "requires_timeout", False) is True:
            raise AgentBindingError("在线 SQL 客户端必须接收 timeout")
        try:
            generate.bind(object(), **({"timeout": 1} if self._timed else {}))
        except TypeError as exc:
            raise AgentBindingError("模型调用签名与生成协议不符") from exc

    def create_workflow(self):
        return AgentTeam(self, config=self.workflow_config)

    def thinking(self, request, *, timeout=None):
        if self._timed:
            return super().thinking(request, timeout=timeout)
        return self.client.generate(request)

    def act(self, response, *, runtime):
        """候选编号来自本次执行视图，不读取团队内部状态。"""
        return runtime.execute_action(self.action, SQLInput(response.sql, runtime.candidate_id))

    def review(self, output):
        return AgentReviewInfo(bool(output.columns), "COLUMN_COUNT" if not output.columns else "")
