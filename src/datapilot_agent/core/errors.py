"""结构化异常体系与单一错误分类源。

所有受控业务异常继承 AgentError，并保持对标准异常类（ValueError/RuntimeError）的兼容继承顺序。
中间件通知和分类缓存由本模块管理，纯分类由追踪与编排共用。
"""
from dataclasses import dataclass
from enum import StrEnum

import httpx

from ..llm.errors import ModelServiceError
from ..resource.errors import QueryError, ResourceDenied


class ErrorCategory(StrEnum):
    """错误归因大类枚举。"""
    MODEL = "MODEL"
    NETWORK = "NETWORK"
    SQL = "SQL"
    PERMISSION = "PERMISSION"
    BUDGET = "BUDGET"
    TIMEOUT = "TIMEOUT"
    VERIFICATION = "VERIFICATION"
    RESOURCE = "RESOURCE"
    INTERNAL = "INTERNAL"


_GROUPS = {
    ErrorCategory.MODEL.value: "MODEL_MISMATCH MODEL_UNAVAILABLE INVALID_RESPONSE TRUNCATED",
    ErrorCategory.NETWORK.value: "NETWORK_ERROR HTTP_ERROR CONNECTION_ERROR",
    ErrorCategory.SQL.value: ("UNKNOWN_COLUMN SQL_ERROR DIALECT_MISMATCH COLUMN_TABLE_MISMATCH "
                              "UNKNOWN_ALIAS AMBIGUOUS_COLUMN"),
    ErrorCategory.PERMISSION.value: "DENIED TOOL_NOT_ALLOWED",
    ErrorCategory.BUDGET.value: "BUDGET_EXHAUSTED",
    ErrorCategory.TIMEOUT.value: "TIMEOUT",
    ErrorCategory.VERIFICATION.value: ("PROBE_ERROR DUPLICATED_ORDER_AMOUNT NET_SALES_MISMATCH COLUMN_COUNT "
                                       "INVALID_PLAN INVALID_ROWS METRIC_MISMATCH INVALID_STRATEGY "
                                       "GRAIN_MISMATCH COUNT_TARGET_MISMATCH DISTINCT_AMOUNT DATE_RANGE_MISMATCH "
                                       "NULL_POLICY_MISMATCH GROUP_BY_MISMATCH ORDER_BY_MISMATCH"),
    ErrorCategory.RESOURCE.value: "QUERY_LIMIT RESOURCE_ERROR TOOL_ERROR",
    ErrorCategory.INTERNAL.value: "RUNTIME_ERROR INTERNAL_ERROR INVALID_INPUT REPEATED_ERROR",
}
CATEGORIES = {code: category for category, codes in _GROUPS.items() for code in codes.split()}
ERROR_CODES = frozenset(CATEGORIES)
STOP_REASONS = ERROR_CODES | {"SUCCESS", "CLARIFY", "MISSING_TOPIC", "UNSUPPORTED", "CANCELLED"}


def request_status(reason):
    """编排、工具和动作共用的请求终态，未知原因按失败处理。"""
    return {"SUCCESS": "success", "DENIED": "denied", "UNSUPPORTED": "unsupported",
            "CLARIFY": "need_clarification", "MISSING_TOPIC": "need_clarification"}.get(reason, "failed")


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
    """供追踪、中间件与编排共用的结构化分类。"""
    code: str
    category: str | None
    status: str
    retryable: bool


def classify_exception(
    exc: BaseException, *, stage="", explicit_code=None, denied=False, middleware_code=None,
) -> ErrorDecision:
    """按超时、权限、探针、结构化错误与显式分类的顺序判定，不读取异常文本。"""
    retryable = False
    status = "failed"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        code = "TIMEOUT"
    elif denied or explicit_code == "DENIED" or isinstance(exc, (PermissionError, ResourceDenied)):
        status = "denied"
        code = explicit_code if explicit_code in ("TOOL_NOT_ALLOWED", "INVALID_INPUT") else "DENIED"
    elif stage in ("probe.build", "probe.execute"):
        code = "PROBE_ERROR"
    elif (isinstance(exc, (AgentError, ModelServiceError))
          and type(exc_code := _as_str(exc.code)) is str and exc_code in ERROR_CODES):
        code = exc_code
        retryable = bool(getattr(exc, "retryable", False))
    elif type(explicit_code) is str and explicit_code in ERROR_CODES:
        code = explicit_code
    elif type(middleware_code) is str and middleware_code in ERROR_CODES:
        code = middleware_code
    elif isinstance(exc, (ConnectionError, httpx.TransportError)):
        code = "NETWORK_ERROR"
    elif isinstance(exc, httpx.HTTPStatusError):
        code = "MODEL_UNAVAILABLE"
    elif isinstance(exc, QueryError):
        code, retryable = "SQL_ERROR", True
    elif isinstance(exc, RuntimeError):
        code = "RUNTIME_ERROR"
    else:
        code = "INTERNAL_ERROR"
    if code == "DENIED":
        status = "denied"
    return ErrorDecision(code, CATEGORIES[code], status, retryable)


@dataclass(frozen=True, eq=False)
class _ExceptionIdentity:
    """以对象身份去重，不受自定义异常的相等性和可哈希性影响。"""

    exc: BaseException

    def __hash__(self):
        return id(self.exc)

    def __eq__(self, other):
        if not isinstance(other, _ExceptionIdentity):
            return NotImplemented
        return self.exc is other.exc


def _notify_middleware(exc, context, stage, middleware) -> str | None:
    """按管道顺序通知所有中间件，并返回首个合法错误码。"""
    found: str | None = None
    for item in middleware:
        raw = _as_str(item.on_error(context, stage, exc))
        if found is None and type(raw) is str and raw in ERROR_CODES:
            found = raw
    return found


def classify_error(
    exc: BaseException,
    *,
    context=None,
    stage: str = "",
    middleware=(),
    notified: dict[int, tuple[BaseException, ErrorDecision]] | set[_ExceptionIdentity] | None = None,
) -> ErrorDecision:
    """分类异常，避免嵌套 Span 重复通知中间件。

    dict 缓存分类结果，使内外层 Span 一致。set 只缓存中间件通知。
    两者都持有异常对象，防止解释器在请求内复用已释放对象的 ID。
    """
    if isinstance(notified, dict):
        cached = notified.get(id(exc))
        if cached is not None and cached[0] is exc:
            return cached[1]
    if isinstance(notified, set) and middleware:
        identity = _ExceptionIdentity(exc)
        if identity in notified:
            middleware = ()
        else:
            notified.add(identity)

    mw_code = _notify_middleware(exc, context, stage, middleware)
    decision = classify_exception(exc, stage=stage, middleware_code=mw_code)

    if isinstance(notified, dict):
        notified[id(exc)] = (exc, decision)
    return decision
