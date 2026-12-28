"""执行状态、业务结果和错误类别分别统计，禁止把异常文本当作错误码。"""
from enum import StrEnum

from ..core.errors import CATEGORIES, ERROR_CODES, STOP_REASONS, ErrorCategory, classify_exception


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
    SEMANTIC_RESOLVE = "semantic.resolve"
    SEMANTIC_ANALYZE = "semantic.analyze"
    SEMANTIC_VALIDATE = "semantic.validate"
    SEMANTIC_REFERENCE = "semantic.reference"
    SEMANTIC_DECISION = "semantic.decision"
    SQL_VALIDATE = "sql.validate"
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
    if exc is not None:
        decision = classify_exception(exc, stage=stage, explicit_code=code, denied=status == "denied")
        status, code = decision.status, decision.code
    elif status == "denied" or code == "DENIED":
        status, code = "denied", code if code in ("TOOL_NOT_ALLOWED", "INVALID_INPUT") else "DENIED"
    if status == "failed" and code not in ERROR_CODES:
        code = "INTERNAL_ERROR"
    # 请求终止原因和非致命警告分开，保留已经成功的查询状态。
    if stage in (TraceStage.REQUEST, TraceStage.SQL_REQUEST):
        reason = _as_str(event.get("stop_reason"))
        if (type(reason) is not str or reason not in STOP_REASONS
                or (reason == "SUCCESS" and status in (TraceStatus.FAILED, TraceStatus.DENIED))):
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
