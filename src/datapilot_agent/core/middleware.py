"""生命周期中间件：追踪、预算、契约、动作权限预检、循环熔断与统一管道。"""
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
import inspect
from inspect import getattr_static
from time import monotonic
from typing import Any

import httpx

from .errors import (
    BudgetExhaustedError,
    ContractViolationError,
    ErrorDecision,
    LoopDetectedError,
    classify_error,
)
from .sql_precheck import is_denied_question, precheck_sql
from ..action.payloads import ClarifyInput, SQLInput, VerifyInput
from ..resource.base import QueryDenied
from ..resource.schema import SchemaResource
from ..action.tool_action import ToolInput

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


@dataclass(frozen=True)
class ActionCall:
    """统一动作调用描述符，承载动作名、载荷与可选追踪元数据。"""

    name: str
    payload: Any
    stage: str = ""
    attempt: int = 0
    candidate_id: str = ""


def _accepts_two_args(fn) -> bool:
    """判断已绑定方法是否采用双参数新签名（不包含可变位置参数）。"""
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        return False
    positional = [
        p for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) == 2


def _invoke_before_action(middleware, context, call: ActionCall) -> None:
    fn = middleware.before_action
    if _accepts_two_args(fn):
        fn(context, call)
    else:
        fn(context, call.name, call.payload)


def _invoke_after_action(middleware, context, call: ActionCall, output) -> None:
    fn = middleware.after_action
    if _accepts_two_args(fn):
        fn(context, call)
    else:
        fn(context, call.name, output)


@contextmanager
def stage_budget(context, cap, clock=None):
    """以秒为单位限制单次调用，兼容不支持传入超时或仅限制网络空闲时间的客户端。"""
    now = clock or monotonic
    start = now()
    timeout = context.stage_timeout(cap, now=start)
    try:
        yield timeout
    except httpx.TimeoutException:
        raise TimeoutError("模型调用超时") from None
    finally:
        if now() >= start + timeout:
            raise TimeoutError("阶段调用超时") from None


def extract_usage(client) -> tuple[int | None, int | None]:
    """按输入、输出顺序取本次模型用量，未返回的计数保留为空。"""
    usage = getattr(client, "last_usage", None)
    if isinstance(usage, dict):
        usage = usage.get("input_tokens"), usage.get("output_tokens")
    if not isinstance(usage, tuple) or len(usage) != 2:
        return None, None
    in_tok, out_tok = usage
    return (
        in_tok if type(in_tok) is int and in_tok >= 0 else None,
        out_tok if type(out_tok) is int and out_tok >= 0 else None,
    )


class AgentMiddleware:
    """中间件基类，默认优先级低于内置守卫。"""

    priority: int = 60

    def around(self, context, stage, **meta):
        return nullcontext()

    def before(self, context, request):
        pass

    def after(self, context, response):
        pass

    def before_action(self, context, action, payload):
        pass

    def after_action(self, context, action, output):
        pass

    def on_error(self, context, stage, exc) -> str | None:
        return None


@contextmanager
def request_span(tracer, request_id, budget, *, queue_timeout=False, queue_detail=True, **meta):
    """以入队时刻为根起点。拿到锁后才知道会话编号，回填实际等待区间。"""
    end = budget.queue_ended_at
    times = dict(started_at=budget.started_at)
    if end is not None:
        times["queue_ms"] = round((end - budget.started_at) * 1000, 3)
    with tracer.span(request_id, "request", budget=budget, **times, **meta) as root:
        if end is not None and queue_detail:
            with tracer.span(request_id, "queue.wait", agent="Web", ended_at=end,
                             budget=budget, **times, **{k: v for k, v in meta.items() if k != "agent"}) as wait:
                if queue_timeout:
                    wait.update(status="failed", error_code="TIMEOUT")
                    root.update(status="failed", error_code="TIMEOUT", stop_reason="TIMEOUT",
                                llm_calls=0, main_calls=0, sql_calls=0, probe_calls=0, cache_hits=0, tool_calls=0)
        yield root


class TracingMiddleware(AgentMiddleware):
    """追踪中间件，恒处于最外层。错误分类统一交由 core/errors.py 处理。"""

    priority: int = 10

    def __init__(self, tracer):
        self.tracer = tracer

    def around(self, context, stage, **meta):
        fields = {**meta, **context.trace_fields()}
        if stage == "request":
            return request_span(self.tracer, context.request_id, context.budget, **fields)
        return self.tracer.span(context.request_id, stage, budget=context.budget, **fields)


class BudgetGuardMiddleware(AgentMiddleware):
    """检查生成次数上限、工具调用上限及单调时钟总截止时间，预算耗尽时在调用前拦截。"""

    priority: int = 20

    def __init__(self, clock=None, max_tool_calls: int | None = None):
        self._clock = clock
        self.max_tool_calls = max_tool_calls
        self.tool_calls = 0

    def _now(self):
        return None if self._clock is None else self._clock()

    def check_budget(self, context):
        """检查请求总时间预算是否已耗尽。"""
        context.budget.check(self._now())

    def reset(self):
        """重置请求级工具调用计数。"""
        self.tool_calls = 0

    def before(self, context, request):
        # 没有修订协议的单轮请求只占首次生成。SQL 的轮次和反馈仍由契约守卫校验。
        attempt = getattr(request, "attempt", 1)
        if type(attempt) is not int or not 1 <= attempt <= context.max_attempts <= 3:
            raise BudgetExhaustedError("Budget exceeded")
        context.stage_timeout(context.llm_timeout, now=self._now())

    def before_action(self, context, action, payload):
        context.budget.check(self._now())
        if action == "verify":
            context.stage_timeout(context.sql_timeout, now=self._now())
        if action.startswith("tool."):
            if self.max_tool_calls is not None and self.tool_calls >= self.max_tool_calls:
                raise BudgetExhaustedError("查询次数已达上限，仅展示已执行的结果。未查询的指标无法确认。")
            self.tool_calls += 1

    def after_action(self, context, action, output):
        context.budget.check(self._now())

    def after(self, context, response):
        context.budget.check(self._now())

    def on_error(self, context, stage, exc):
        if isinstance(exc, ValueError) and str(exc) == "Budget exceeded":
            return "BUDGET_EXHAUSTED"
        return None


class ModelContractGuard(AgentMiddleware):
    """通用生成契约只核对身份和终态，具体响应类型由角色检查。"""
    priority = 30

    def before(self, context, request):
        if (getattr(request, "request_id", None) != context.request_id
                or getattr(request, "model_version", None) != context.model_version):
            raise ContractViolationError("INVALID_INPUT")

    def after(self, context, response):
        if (getattr(response, "request_id", None) != context.request_id
                or getattr(response, "model_version", None) != context.model_version
                or getattr(response, "source", None) != context.source):
            raise ContractViolationError("INVALID_RESPONSE")
        if getattr(response, "finish_reason", None) != "stop":
            raise ContractViolationError("TRUNCATED")


class ContractGuardMiddleware(AgentMiddleware):
    """校验生成请求/响应契约及模型/策略身份绑定，防止配置漂移。"""

    priority: int = 30

    def before(self, context, request):
        if (type(getattr(request, "attempt", None)) is not int
                or request.request_id != context.request_id or request.model_version != context.model_version
                or request.dialect != context.dialect or not request.schema or not request.rules
                or (request.attempt == 1) != (request.feedback is None)):
            raise ContractViolationError("INVALID_INPUT")

    def after(self, context, response):
        if getattr(response, "finish_reason", None) != "stop":
            raise ContractViolationError("TRUNCATED")
        if (getattr(response, "request_id", None) != context.request_id
                or getattr(response, "model_version", None) != context.model_version
                or not isinstance(getattr(response, "sql", None), str)
                or not response.sql.strip() or getattr(response, "source", None) != context.source):
            raise ContractViolationError("INVALID_RESPONSE", "Invalid generation response")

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

    @staticmethod
    def validate_client_identity(context, client, *, client_prompt: str) -> None:
        """核对主模型/规划模型客户端身份与上下文绑定一致。"""
        if (getattr(client, "provider", "openai") != context.provider
                or getattr(client, "model", "unknown") != context.model_version
                or getattr(client, "prompt_version", client_prompt) != client_prompt):
            raise ContractViolationError("MODEL_MISMATCH")

    def on_error(self, context, stage, exc):
        if isinstance(exc, RuntimeError) and str(exc) == "MODEL_MISMATCH":
            return "MODEL_MISMATCH"
        if isinstance(exc, ValueError):
            text = str(exc)
            if text in ("INVALID_INPUT", "TRUNCATED"):
                return text
            if text == "Invalid generation response":
                return "INVALID_RESPONSE"
        return None


class PermissionGuardMiddleware(AgentMiddleware):
    """调用资源前检查动作、自然语言越权与只读 SQL 权限。SQLite 授权回调作为兜底防线继续保留。"""

    priority: int = 40

    def __init__(self, *, allowed_actions=ALLOWED_ACTIONS, allowed_tables=None, policy=None):
        self.policy = policy
        self.allowed_actions = frozenset(allowed_actions)
        self.allowed_tables = frozenset(
            SchemaResource.columns if allowed_tables is None else allowed_tables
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


class LoopGuardMiddleware(AgentMiddleware):
    """请求级循环熔断：拦截重复 SQL 错误组合与主模型重复工具子查询。"""

    priority: int = 50

    def __init__(self):
        self.seen_failures: set[tuple[str, str]] = set()
        self.seen_actions: set[tuple[str, str]] = set()

    def before_action(self, context, action, payload):
        if action in ("tool.query_sales", "tool.compare_months") and isinstance(payload, str):
            key = (action, payload.strip())
            if key in self.seen_actions:
                raise LoopDetectedError("MainAgent 重复请求相同查询，已停止。")
            self.seen_actions.add(key)

    def check_failure(self, sql: str, code: str) -> None:
        """若相同 SQL 与错误码再次出现则立即熔断。"""
        if (sql.strip(), code) in self.seen_failures:
            raise LoopDetectedError("重复生成相同 SQL 和错误，已停止")

    def record_failure(self, sql: str, code: str) -> None:
        """记录已出现的 SQL 与错误码组合。"""
        self.seen_failures.add((sql.strip(), code))

    def has_failure(self, sql: str, code: str) -> bool:
        """判断是否已记录过该 SQL 与错误码组合。"""
        return (sql.strip(), code) in self.seen_failures

    def reset(self) -> None:
        """清理请求级熔断状态，避免跨请求串扰。"""
        self.seen_failures.clear()
        self.seen_actions.clear()


class MiddlewarePipeline:
    """按优先级稳定排序的洋葱式中间件管道，统一驱动生命周期钩子与异常分类。"""

    def __init__(self, middlewares=()):
        self.middlewares: tuple[AgentMiddleware, ...] = tuple(
            sorted(middlewares, key=lambda m: getattr(m, "priority", 60))
        )
        self._notified: dict[int, ErrorDecision] = {}

    @classmethod
    def with_defaults(
        cls,
        middleware=(),
        *,
        clock=None,
        include_loop: bool = True,
        contract_guard=ContractGuardMiddleware,
        max_tool_calls: int | None = None,
    ) -> "MiddlewarePipeline":
        """补齐缺失的内置守卫并按优先级稳定排序。"""
        items = list(middleware)
        if not any(isinstance(m, BudgetGuardMiddleware) for m in items):
            items.append(BudgetGuardMiddleware(clock=clock, max_tool_calls=max_tool_calls))
        if contract_guard is not None and not any(isinstance(m, contract_guard) for m in items):
            items.append(contract_guard())
        if not any(isinstance(m, PermissionGuardMiddleware) for m in items):
            items.append(PermissionGuardMiddleware())
        if include_loop and not any(isinstance(m, LoopGuardMiddleware) for m in items):
            items.append(LoopGuardMiddleware())
        return cls(items)

    def get(self, cls):
        """返回首个匹配类型的中间件实例，不存在时返回 None。"""
        for m in self.middlewares:
            if isinstance(m, cls):
                return m
        return None

    @contextmanager
    def around(self, context, stage, **meta):
        """按优先级从外到内依次进入所有中间件的 around 上下文。"""
        with ExitStack() as stack:
            event = {}
            for m in self.middlewares:
                record = stack.enter_context(m.around(context, stage, **meta))
                if record is not None:
                    event = record
            yield event

    def before(self, context, request) -> None:
        for m in self.middlewares:
            m.before(context, request)

    def after(self, context, response) -> None:
        for m in reversed(self.middlewares):
            m.after(context, response)

    def run_action(self, context, call: ActionCall, runner, *, on_denied=None):
        """执行受控动作：前置守卫 -> runner -> 后置钩子。

        若前置守卫抛出 QueryDenied 且提供了 on_denied，则构造拒绝结果并执行 after_action，
        确保观察者与自定义中间件的钩子配对完整，同时绝不调用底层 runner。
        """
        budget = self.get(BudgetGuardMiddleware)
        try:
            for m in self.middlewares:
                _invoke_before_action(m, context, call)
        except QueryDenied as exc:
            if on_denied is None:
                raise
            runner = partial(on_denied, exc)
        if budget is not None:
            budget.check_budget(context)
        output = runner()
        # 同步动作返回后先核对截止时间，避免后置钩子消费已经逾期的成功结果。
        if budget is not None:
            budget.check_budget(context)
        for m in reversed(self.middlewares):
            _invoke_after_action(m, context, call, output)
        if budget is not None:
            budget.check_budget(context)
        return output

    def classify_error(self, context, stage: str, exc: BaseException) -> ErrorDecision:
        """委托 core/errors.py 进行单一源异常分类，并按异常对象 ID 去重通知。"""
        return classify_error(
            exc,
            context=context,
            stage=stage,
            middleware=self.middlewares,
            notified=self._notified,
        )

    def reset(self) -> None:
        """重置请求级错误通知缓存及有状态守卫。"""
        self._notified.clear()
        loop_guard = self.get(LoopGuardMiddleware)
        if loop_guard is not None:
            loop_guard.reset()
        budget_guard = self.get(BudgetGuardMiddleware)
        if budget_guard is not None:
            budget_guard.reset()
