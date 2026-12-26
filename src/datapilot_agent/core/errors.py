"""结构化异常体系与单一错误分类源。

所有受控业务异常继承 AgentError，并保持对标准异常类（ValueError/RuntimeError）的兼容继承顺序，
确保现有按标准异常捕获的调用方不受影响。错误分类结果统一查询 tracer.status.CATEGORIES，
不在此处复制第二份分类映射表。
"""
from dataclasses import dataclass
from enum import StrEnum

import httpx

from ..llm.errors import ModelServiceError
from ..resource.errors import ResourceDenied, QueryError
from ..tracer.status import CATEGORIES, ERROR_CODES, STOP_REASONS


def _as_str(value):
    return value.value if isinstance(value, StrEnum) else value


class AgentError(Exception):
    """Agent 框架受控异常基类，携带预定义错误码与可重试标记。"""

    code: str = "INTERNAL_ERROR"
    retryable: bool = False

    def __init__(self, message: str = "", *, code: str | None = None, retryable: bool | None = None):
        resolved_code = type(self).code if code is None else _as_str(code)
        self.code = resolved_code
        self.retryable = type(self).retryable if retryable is None else bool(retryable)
        super().__init__(message or resolved_code)


class AgentConfigurationError(ValueError, AgentError):
    """装配策略或依赖不合法。"""
    code = "INVALID_INPUT"


class AgentBindingError(AgentConfigurationError):
    """所需依赖缺失或类型不符。"""


class AgentLifecycleError(RuntimeError, AgentError):
    """未构建、重复绑定或同实例重入。"""
    code = "RUNTIME_ERROR"


class AgentReviewError(ValueError, AgentError):
    """动作完成但业务检查未批准。"""
    code = "INVALID_RESPONSE"


class BudgetExhaustedError(ValueError, AgentError):
    """生成次数或预算耗尽异常，兼容 ValueError 捕获。"""

    code: str = "BUDGET_EXHAUSTED"
    retryable: bool = False

    def __init__(self, message: str = "Budget exceeded"):
        self.code = type(self).code
        self.retryable = type(self).retryable
        ValueError.__init__(self, message)


class ContractViolationError(ValueError, AgentError):
    """请求/响应契约违规异常，仅接受已注册错误码，兼容 ValueError 捕获。"""

    code: str = "INVALID_RESPONSE"
    retryable: bool = False

    def __init__(self, code: str, message: str = ""):
        raw_code = _as_str(code)
        if type(raw_code) is not str or raw_code not in ERROR_CODES:
            raise ValueError(f"非法的契约错误码：{raw_code!r}")
        self.code = raw_code
        self.retryable = False
        ValueError.__init__(self, message or raw_code)


class LoopDetectedError(RuntimeError, AgentError):
    """检测到重复 SQL 与相同错误循环，兼容 RuntimeError 捕获。"""

    code: str = "REPEATED_ERROR"
    retryable: bool = False

    def __init__(self, message: str = "重复生成相同 SQL 和错误，已停止"):
        self.code = type(self).code
        self.retryable = type(self).retryable
        RuntimeError.__init__(self, message)


@dataclass(frozen=True)
class ErrorDecision:
    """异常分类决策结果，供追踪、中间件与上层编排统一消费。"""

    code: str
    category: str | None
    status: str
    retryable: bool


def _notify_middleware(
    exc: BaseException,
    context,
    stage: str,
    middleware,
    notified: dict[int, ErrorDecision] | set[int] | None,
) -> str | None:
    """按异常对象 ID 去重，通知中间件 on_error 并返回首个合法错误码。"""
    if not middleware:
        return None
    if isinstance(notified, set):
        exc_id = id(exc)
        if exc_id in notified:
            return None
        notified.add(exc_id)
    found: str | None = None
    for item in middleware:
        raw = _as_str(item.on_error(context, stage, exc))
        if found is None and type(raw) is str and raw in STOP_REASONS:
            found = raw
    return found


def _decision(code: str, *, status: str | None = None, retryable: bool = False) -> ErrorDecision:
    resolved_status = status if status is not None else ("denied" if code == "DENIED" else "failed")
    return ErrorDecision(
        code=code,
        category=CATEGORIES.get(code),
        status=resolved_status,
        retryable=retryable,
    )


def classify_error(
    exc: BaseException,
    *,
    context=None,
    stage: str = "",
    middleware=(),
    notified: dict[int, ErrorDecision] | set[int] | None = None,
) -> ErrorDecision:
    """按严格优先级对异常分类，并按 notified 防止嵌套 Span 重复通知中间件。

    notified 传入 dict 时缓存 ErrorDecision，确保内外层拿到的分类结果一致；
    传入 set 时保持仅去重 on_error 通知的兼容行为。

    优先级：
    1. 超时（TimeoutError/QueryTimeout/httpx.TimeoutException）-> TIMEOUT（不可降级）
    2. 权限拒绝（PermissionError/QueryDenied）-> DENIED（不可降级）
    3. 结构化异常（AgentError/ModelServiceError）的合法 code
    4. 中间件 on_error 返回的合法错误码
    5. 网络/HTTP/SQL 已知异常映射
    6. RuntimeError -> RUNTIME_ERROR，其余 -> INTERNAL_ERROR
    """
    exc_id = id(exc)
    if isinstance(notified, dict) and exc_id in notified:
        return notified[exc_id]

    mw_code = _notify_middleware(exc, context, stage, middleware, notified)

    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        decision = _decision("TIMEOUT", status="failed", retryable=False)
    elif isinstance(exc, (PermissionError, ResourceDenied)):
        decision = _decision("DENIED", status="denied", retryable=False)
    elif isinstance(exc, (AgentError, ModelServiceError)) and (
        type(exc_code := _as_str(getattr(exc, "code", None))) is str and exc_code in STOP_REASONS
    ):
        decision = _decision(exc_code, retryable=bool(getattr(exc, "retryable", False)))
    elif mw_code is not None:
        decision = _decision(mw_code)
    elif isinstance(exc, (ConnectionError, httpx.TransportError)):
        decision = _decision("NETWORK_ERROR", status="failed", retryable=False)
    elif isinstance(exc, httpx.HTTPStatusError):
        decision = _decision("MODEL_UNAVAILABLE", status="failed", retryable=False)
    elif isinstance(exc, QueryError):
        decision = _decision("SQL_ERROR", status="failed", retryable=True)
    elif isinstance(exc, RuntimeError):
        decision = _decision("RUNTIME_ERROR", status="failed", retryable=False)
    else:
        decision = _decision("INTERNAL_ERROR", status="failed", retryable=False)

    if isinstance(notified, dict):
        notified[exc_id] = decision
    return decision
