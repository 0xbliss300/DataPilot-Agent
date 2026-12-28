"""SQL 工作流的生成契约与查询权限预检。"""
from inspect import getattr_static

from .errors import ContractViolationError
from .middleware import AgentMiddleware, ModelContractGuard
from .sql_precheck import is_denied_question, precheck_sql
from ..action.payloads import ClarifyInput, SQLInput, VerifyInput
from ..action.tool_action import ToolInput
from ..resource.errors import QueryDenied
from ..resource.schema import SchemaResource

ALLOWED_ACTIONS = frozenset({
    "clarify",
    "sql",
    "verify",
    "render",
    "monthly",
    "tool.query_sales",
    "tool.compare_months",
    "tool.plan_monthly",
    "tool.invoke",
})

# 限制包含敏感文本的参数只能走对应的权限检查，避免借渲染等动作跳过预检。
_GUARDED_INPUTS = {ToolInput: "tool.invoke", SQLInput: "sql", VerifyInput: "verify", ClarifyInput: "clarify"}
_MISSING = object()


class ContractGuardMiddleware(ModelContractGuard):
    """在通用生成契约上增加 SQL 修订协议以及响应内容检查。"""

    response_error_message = "Invalid generation response"

    def before(self, context, request):
        super().before(context, request)
        attempt = getattr(request, "attempt", None)
        feedback = getattr(request, "feedback", _MISSING)
        if (type(attempt) is not int
                or getattr(request, "dialect", None) != context.dialect
                or not getattr(request, "schema", None) or not getattr(request, "rules", None)
                or feedback is _MISSING or (attempt == 1) != (feedback is None)):
            raise ContractViolationError("INVALID_INPUT")

    def after(self, context, response):
        # SQL 的多轮修复先判断模型是否截断，再检查身份和可执行内容。
        self._check_finish_reason(response)
        self._check_response_identity(context, response)
        sql = getattr(response, "sql", None)
        if not isinstance(sql, str) or not sql.strip():
            raise ContractViolationError("INVALID_RESPONSE", self.response_error_message)

    @staticmethod
    def validate_sql_bindings(context, client, policy) -> None:
        """在实际使用前核对 SQL 客户端与复查策略，兼容不声明版本的旧回放客户端。"""
        for key, expected in (("provider", context.provider), ("model", context.model_version),
                              ("prompt_version", context.prompt_version)):
            # 避免触发旧客户端 __getattr__ 动态生成不存在的身份属性。
            if getattr_static(client, key, None) is not None and getattr(client, key) != expected:
                raise ContractViolationError("INVALID_INPUT")
        cfg = context.verification
        if ((policy.strategy, policy.threshold, policy.ratio)
                != (cfg.strategy, cfg.risk_threshold, cfg.probe_budget_ratio)
                or (cfg.seed is not None and policy.config.seed != cfg.seed)):
            raise ValueError("复查策略与上下文不一致")


class PermissionGuardMiddleware(AgentMiddleware):
    """调用资源前检查动作、自然语言越权与只读 SQL 权限。SQLite 授权回调作为兜底防线继续保留。"""

    priority: int = 40

    def __init__(self, *, allowed_actions=ALLOWED_ACTIONS, allowed_tables=None, policy=None):
        self.policy = policy
        self.allowed_actions = frozenset(allowed_actions)
        self.allowed_tables = frozenset(
            (policy.allowed_tables if policy else SchemaResource.columns) if allowed_tables is None else allowed_tables
        )

    def before_action(self, context, action, payload):
        if action not in self.allowed_actions:
            raise QueryDenied(f"动作未获授权：{action}")
        # 老调用者可直接传文本。结构化输入必须与动作匹配，字段类型异常一律拒绝。
        guarded_action = _GUARDED_INPUTS.get(type(payload))
        if guarded_action is not None and guarded_action != action:
            raise QueryDenied("动作与参数类型不匹配")
        if action in ("sql", "verify"):
            sql = payload.sql if guarded_action else payload
            if type(sql) is not str:
                raise QueryDenied("SQL 动作参数类型错误")
            tables = self.allowed_tables
            if self.policy is not None:
                tables = tables & self.policy.allowed_tables
            precheck_sql(sql, allowed_tables=tables,
                         allowed_functions=self.policy.allowed_functions if self.policy else None)
        if action in ("clarify", "tool.query_sales", "tool.compare_months"):
            if guarded_action == "clarify":
                payload = payload.question
            if type(payload) is not str:
                raise QueryDenied("问题参数类型错误")
            if is_denied_question(payload):
                raise QueryDenied("仅允许查询已授权的订单和退款字段。")
