"""执行状态、业务结果和错误类别分别统计，禁止把异常文本当作错误码。"""
from enum import StrEnum

import httpx

from ..resource.errors import ResourceDenied, QueryError


class TraceStatus(StrEnum):
    """追踪阶段终态枚举。"""
    SUCCESS = "success"
    FAILED = "failed"
    DENIED = "denied"
    RETRY = "retry"
    SKIPPED = "skipped"
    NEED_CLARIFICATION = "need_clarification"
    UNSUPPORTED = "unsupported"


class TraceStage(StrEnum):
    """追踪阶段名称枚举。"""
    REQUEST = "request"
    AGENT_THINKING = "agent.thinking"
    AGENT_ACT = "agent.act"
    AGENT_REVIEW = "agent.review"
    AGENT_FINALIZE = "agent.finalize"
    QUEUE_WAIT = "queue.wait"
    MAIN_GENERATE = "main.generate"
    PLANNER_RUN = "planner.run"
    PLANNER_VALIDATE = "planner.validate"
    PLANNER_CHECK = "planner.check"
    PLANNER_REPLAN = "planner.replan"
    TOOL_INVOKE = "tool.invoke"
    TOOL_QUERY_SALES = "tool.query_sales"
    TOOL_COMPARE_MONTHS = "tool.compare_months"
    SQL_REQUEST = "sql.request"
    RESOLVE = "resolve"
    MEMORY_RESOLVE = "memory.resolve"
    MEMORY_MERGE = "memory.merge"
    MEMORY_PENDING = "memory.pending"
    MEMORY_CANCEL = "memory.cancel"
    MEMORY_COMMIT = "memory.commit"
    MEMORY_RELEASE = "memory.release"
    MONTHLY = "monthly"
    MONTHLY_VERIFY = "monthly.verify"
    ATTEMPT = "attempt"
    LLM_GENERATE = "llm.generate"
    SQL_EXECUTE = "sql.execute"
    SQL_CACHE = "sql.cache"
    VERIFY = "verify"
    REVIEW = "review"
    RENDER = "render"
    RISK_SCORE = "risk.score"
    POLICY_DECIDE = "policy.decide"
    PROBE_BUILD = "probe.build"
    PROBE_EXECUTE = "probe.execute"
    VERIFY_DECISION = "verify.decision"
    UNKNOWN = "unknown"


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


class Verdict(StrEnum):
    """复查结论枚举。"""
    PASS = "pass"
    REVISE = "revise"
    SKIPPED = "skipped"
    NOT_APPLICABLE = "not_applicable"
    ERROR = "error"


class SkipReason(StrEnum):
    """策略跳过与决策原因枚举。"""
    DISABLED = "DISABLED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    ALREADY_VERIFIED = "ALREADY_VERIFIED"
    REVISED_UNVERIFIED = "REVISED_UNVERIFIED"
    NOT_SELECTED = "NOT_SELECTED"
    QUOTA_USED = "QUOTA_USED"
    SELECTED = "SELECTED"
    SAMPLED = "SAMPLED"
    NOT_SAMPLED = "NOT_SAMPLED"
    BELOW_THRESHOLD = "BELOW_THRESHOLD"
    THRESHOLD_MET = "THRESHOLD_MET"
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    UNAVAILABLE = "UNAVAILABLE"
    STRATEGY_F = "STRATEGY_F"
    EMPTY_RESULT = "EMPTY_RESULT"
    UNSUPPORTED_METRIC = "UNSUPPORTED_METRIC"
    UNSUPPORTED_SHAPE = "UNSUPPORTED_SHAPE"
    UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"
    ALREADY_REVIEWED = "ALREADY_REVIEWED"


STATUSES = frozenset(item.value for item in TraceStatus)
VERDICTS = frozenset(item.value for item in Verdict)
_GROUPS = {
    ErrorCategory.MODEL.value: "MODEL_MISMATCH MODEL_UNAVAILABLE INVALID_RESPONSE TRUNCATED",
    ErrorCategory.NETWORK.value: "NETWORK_ERROR HTTP_ERROR CONNECTION_ERROR",
    ErrorCategory.SQL.value: "UNKNOWN_COLUMN SQL_ERROR",
    ErrorCategory.PERMISSION.value: "DENIED TOOL_NOT_ALLOWED",
    ErrorCategory.BUDGET.value: "BUDGET_EXHAUSTED",
    ErrorCategory.TIMEOUT.value: "TIMEOUT",
    ErrorCategory.VERIFICATION.value: ("PROBE_ERROR DUPLICATED_ORDER_AMOUNT NET_SALES_MISMATCH COLUMN_COUNT "
                                       "INVALID_PLAN INVALID_ROWS METRIC_MISMATCH INVALID_STRATEGY"),
    ErrorCategory.RESOURCE.value: "QUERY_LIMIT RESOURCE_ERROR TOOL_ERROR",
    ErrorCategory.INTERNAL.value: "RUNTIME_ERROR INTERNAL_ERROR INVALID_INPUT REPEATED_ERROR",
}
CATEGORIES = {code: category for category, codes in _GROUPS.items() for code in codes.split()}
ERROR_CODES = frozenset(CATEGORIES)
STOP_REASONS = ERROR_CODES | {"SUCCESS", "CLARIFY", "MISSING_TOPIC", "UNSUPPORTED", "CANCELLED"}


def _as_str(value):
    return value.value if isinstance(value, StrEnum) else value


def normalize_status(event, exc):
    """原位规范阶段终态。显式业务分类优先，超时和权限拒绝不可降级。"""
    stage = _as_str(event.get("stage"))
    if isinstance(event.get("stage"), StrEnum):
        event["stage"] = stage
    status = _as_str(event.get("status"))
    if type(status) is not str or status not in STATUSES:
        status = "failed"
    code = _as_str(event.get("error_code"))
    if type(code) is not str or code not in STOP_REASONS:
        code = None
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        status, code = "failed", "TIMEOUT"
    elif status == "denied" or code == "DENIED" or isinstance(exc, (PermissionError, ResourceDenied)):
        status, code = "denied", code if code in ("TOOL_NOT_ALLOWED", "INVALID_INPUT") else "DENIED"
    elif exc is not None and stage in ("probe.build", "probe.execute"):
        status, code = "failed", "PROBE_ERROR"
    elif exc is not None and type(exc_code := _as_str(getattr(exc, "code", None))) is str and exc_code in ERROR_CODES:
        status, code = ("denied" if exc_code == "DENIED" else "failed"), exc_code
    elif isinstance(exc, (ConnectionError, httpx.TransportError)):
        status, code = "failed", "NETWORK_ERROR"
    elif isinstance(exc, httpx.HTTPStatusError):
        status, code = "failed", "MODEL_UNAVAILABLE"
    elif isinstance(exc, QueryError):
        status, code = "failed", "SQL_ERROR"
    elif exc is not None:
        status = "failed"
        code = code or "INTERNAL_ERROR"
    if status == "failed" and code not in ERROR_CODES:
        code = "INTERNAL_ERROR"
    # 请求终止原因和非致命警告分开，保留已经成功的查询状态。
    if stage in ("request", "sql.request"):
        reason = _as_str(event.get("stop_reason"))
        if type(reason) is not str or reason not in STOP_REASONS:
            event["stop_reason"] = code if status != "success" else "SUCCESS"
        else:
            event["stop_reason"] = reason
        warnings = event.get("warning_codes")
        warnings = [_as_str(x) for x in warnings[:32]] if type(warnings) in (tuple, list) else []
        if event.get("warning") is True:
            warnings.append("PROBE_ERROR")
        if event.get("revised_unverified") is True:
            warnings.append("REVISED_UNVERIFIED")
        event["warning_codes"] = warnings
    event.update(status=status, ok=status == "success", error_code=code,
                 error_category=CATEGORIES.get(code))
