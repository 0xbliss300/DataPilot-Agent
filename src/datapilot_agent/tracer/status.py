"""执行状态、业务结果和错误类别分别统计，禁止把异常文本当作错误码。"""
import httpx

from ..resource.base import QueryDenied, QueryError

STATUSES = frozenset("success failed denied retry skipped need_clarification unsupported".split())
VERDICTS = frozenset("pass revise skipped not_applicable error".split())
_GROUPS = {
    "MODEL": "MODEL_MISMATCH MODEL_UNAVAILABLE INVALID_RESPONSE TRUNCATED",
    "NETWORK": "NETWORK_ERROR",
    "SQL": "UNKNOWN_COLUMN SQL_ERROR",
    "PERMISSION": "DENIED",
    "BUDGET": "BUDGET_EXHAUSTED",
    "TIMEOUT": "TIMEOUT",
    "VERIFICATION": ("PROBE_ERROR DUPLICATED_ORDER_AMOUNT NET_SALES_MISMATCH COLUMN_COUNT "
                     "INVALID_PLAN INVALID_ROWS METRIC_MISMATCH INVALID_STRATEGY"),
    "RESOURCE": "QUERY_LIMIT RESOURCE_ERROR",
    "INTERNAL": "RUNTIME_ERROR INTERNAL_ERROR INVALID_INPUT REPEATED_ERROR",
}
CATEGORIES = {code: category for category, codes in _GROUPS.items() for code in codes.split()}
ERROR_CODES = frozenset(CATEGORIES)
STOP_REASONS = ERROR_CODES | {"SUCCESS", "CLARIFY", "MISSING_TOPIC", "UNSUPPORTED"}


def normalize_status(event, exc):
    """原位规范阶段终态。显式业务分类优先，超时和权限拒绝不可降级。"""
    status = event.get("status")
    if type(status) is not str or status not in STATUSES:
        status = "failed"
    code = event.get("error_code")
    if type(code) is not str or code not in STOP_REASONS:
        code = None
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        status, code = "failed", "TIMEOUT"
    elif status == "denied" or code == "DENIED" or isinstance(exc, (PermissionError, QueryDenied)):
        status, code = "denied", "DENIED"
    elif exc is not None and event.get("stage") in ("probe.build", "probe.execute"):
        status, code = "failed", "PROBE_ERROR"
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
    if event.get("stage") in ("request", "sql.request"):
        reason = event.get("stop_reason")
        if type(reason) is not str or reason not in STOP_REASONS:
            event["stop_reason"] = code if status != "success" else "SUCCESS"
        warnings = event.get("warning_codes")
        warnings = list(warnings[:32]) if type(warnings) in (tuple, list) else []
        if event.get("warning") is True:
            warnings.append("PROBE_ERROR")
        if event.get("revised_unverified") is True:
            warnings.append("REVISED_UNVERIFIED")
        event["warning_codes"] = warnings
    event.update(status=status, ok=status == "success", error_code=code,
                 error_category=CATEGORIES.get(code))
