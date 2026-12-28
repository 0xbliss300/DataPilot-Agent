"""版本化追踪快照。导入旧日志与实时写入共用同一字段、类型及取值边界。"""
from dataclasses import dataclass
from enum import StrEnum
import re

from ..resource.stats import TRACE_RESOURCE_FIELDS, TRACE_RESOURCE_TYPES
from .status import CATEGORIES, STATUSES, STOP_REASONS, SkipReason, TraceStage, VERDICTS

SCHEMA_VERSION = "2"
# 标识是公开追踪协议的一部分，运行时从业务请求或扩展注册中读取的名称不可自动导出。
_AGENTS = frozenset("""Web MainAgent PlannerAgent AgentTeam SalesTool ClarifierAgent ClarifyAction
                      ConversableAgent DateAgent ToolAgent SQLAnalystAgent SQLAction VerifierAgent
                      RenderAction ToolAction""".split())
_AGENT_NAMES = frozenset({"main", "planner", "sql_analyst", "date", "tool"})
_TOOL_NAMES = frozenset({"query_sales", "compare_months", "month_offset"})
_PROVIDERS = frozenset({"mock", "local", "rl", "vllm", "openai", "anthropic", "dual", "templates", "unknown"})
_BOOL = set("""ok cache_hit model_verified read_only executed triggered eligible completed selected
              counterexample warning revised_unverified approved""".split())
_COUNT = set("""turn attempt input_tokens output_tokens max_attempts max_rows main_calls replans tool_calls
               llm_calls sql_calls probe_calls cache_hits snapshot_index seed row_count sql_precheck_denied""".split())
_COUNT.update(key for key, kind in TRACE_RESOURCE_FIELDS.values() if kind is int)
_NUM = set("""deadline llm_timeout sql_timeout stage_timeout stage_timeout_ms elapsed_ms self_ms start_offset_ms
              end_offset_ms budget_total_ms budget_remaining_before_ms budget_remaining_after_ms
              queue_ms""".split())
_NUM.update(key for key, kind in TRACE_RESOURCE_FIELDS.values() if kind is float)
_RATIO = {"risk", "risk_threshold", "probe_budget_ratio"}
_LABEL = set("""conv_id request_id root_request_id parent_request_id candidate_id previous_candidate_id
                snapshot_id permission_version model_version prompt_version
                trace_id span_id parent_span_id""".split())
_REASON = STOP_REASONS | frozenset(item.value for item in SkipReason)
_ENUM = {
    "stage": set(item.value for item in TraceStage),
    "agent": _AGENTS, "agent_name": _AGENT_NAMES, "tool_name": _TOOL_NAMES,
    "resource_name": TRACE_RESOURCE_TYPES.keys(),
    "resource_type": frozenset(kind.value for kind in TRACE_RESOURCE_TYPES.values()),
    "provider": _PROVIDERS, "source": _PROVIDERS,
    "schema_version": {SCHEMA_VERSION}, "status": STATUSES, "verdict": VERDICTS,
    "error_category": set(CATEGORIES.values()), "error_code": STOP_REASONS,
    "stop_reason": STOP_REASONS, "revision_reason": STOP_REASONS, "reason": _REASON,
    "dialect": {"sqlite"}, "strategy": {"F", "H", "I"}, "snapshot": {"A", "B"},
    "run_stage": set("RECEIVED RESOLVE GENERATE EXECUTE VERIFY RENDER WAIT_USER FAILED DONE DENIED".split()),
    "semantic_status": {"VERIFIED", "UNVERIFIED", "NOT_APPLICABLE", "VERIFICATION_ERROR", "MISMATCH"},
    "evidence": {"template", "probe", "reference", "counterexample", "none"},
    "validation_stage": {"precheck", "execute"},
    "sql_purpose": {"candidate", "reference"},
    "monthly_source": {"model", "fallback"}, "metric": {"net", "paid", "refunds", "orders"},
    "rule": {"NET_SALES", "DUPLICATED_ORDER_AMOUNT", "NET_SALES_MISMATCH", "GRAIN_MISMATCH",
             "METRIC_MISMATCH", "COUNT_TARGET_MISMATCH", "DISTINCT_AMOUNT", "DATE_RANGE_MISMATCH",
             "NULL_POLICY_MISMATCH", "GROUP_BY_MISMATCH", "ORDER_BY_MISMATCH", "INVALID_ROWS"},
    "replan_strategy": {"RANGE", "SPLIT"},
}
_MEMORY_FIELDS = frozenset("""metric target baseline comparison dimensions refund_basis unit display_unit
                              storage_unit year month baseline_month confirmed_topic""".split())
_LIST = {**{key: _MEMORY_FIELDS for key in ("explicit_fields", "inherited_fields", "derived_fields", "missing_fields")},
         "semantic_risks": {"JOIN_FANOUT", "GRAIN_MISMATCH", "COUNT_TARGET_MISMATCH", "LEFT_JOIN_FILTERED",
                            "DISTINCT_AMOUNT", "DATE_RANGE_MISMATCH", "NULL_POLICY_MISMATCH",
                            "GROUP_BY_MISMATCH", "ORDER_BY_MISMATCH", "METRIC_MISMATCH"},
         "tags": {"refund_fanout", "nullable_side_filtered", "distinct_amount", "inclusive_month_end"},
         "warning_codes": {"PROBE_ERROR", "REVISED_UNVERIFIED"}}
_UTC = {"started_at", "ended_at"}
ALLOWED_FIELDS = frozenset(_BOOL | _COUNT | _NUM | _RATIO | _LABEL | _ENUM.keys() | _LIST.keys() | _UTC)
_SENSITIVE = re.compile(r"sk-|secret|password|api[_-]?key|bearer|select|insert|delete|drop|update|token", re.I)


def sanitize_span(row):
    """仅接受平铺字典；丢弃非法值，列表只保留已登记标签，缺失用量允许 null。"""
    out = {}
    for key, v in row.items():
        if type(key) is not str or key not in ALLOWED_FIELDS:
            continue
        if isinstance(v, StrEnum):
            v = v.value
        if v is None:
            if key not in {"stage", "status", "schema_version", "trace_id", "span_id"}:
                out[key] = None
        elif key in _BOOL and type(v) is bool:
            out[key] = v
        elif key in _COUNT and type(v) is int and 0 <= v < 2**63:
            out[key] = v
        elif (key in _NUM or key in _RATIO) and type(v) in (float, int) and 0 <= v <= (1 if key in _RATIO else 1e18):
            out[key] = v
        elif key in _LIST and type(v) in (tuple, list):
            items = (x.value if isinstance(x, StrEnum) else x for x in v[:34])
            out[key] = list(dict.fromkeys(x for x in items if type(x) is str and x in _LIST[key]))
        elif type(v) is str:
            if key in _ENUM and v in _ENUM[key]:
                out[key] = v
            elif (key == "model_version" and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}/[a-zA-Z0-9._:-]{1,96}", v)
                  and not _SENSITIVE.search(v)):
                out[key] = v
            elif (key in _LABEL and re.fullmatch(r"[a-zA-Z0-9._:#-]{1,128}", v)
                  and not _SENSITIVE.search(v)):
                out[key] = v
            elif key in _UTC and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}Z", v):
                out[key] = v
    return out


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """结束后只存不可变标量和元组。兼容字典视图每次都创建独立副本。"""
    trace_id: str
    span_id: str
    stage: str
    schema_version: str
    parent_span_id: str | None
    status: str
    elapsed_ms: float
    self_ms: float
    fields: tuple

    def _field(self, key: str):
        return next((v for k, v in self.fields if k == key), None)

    @property
    def conv_id(self):
        return self._field("conv_id")

    @property
    def request_id(self):
        return self._field("request_id")

    @property
    def root_request_id(self):
        return self._field("root_request_id")

    @property
    def parent_request_id(self):
        return self._field("parent_request_id")

    @property
    def agent(self):
        return self._field("agent")

    @property
    def started_at(self):
        return self._field("started_at")

    @property
    def ended_at(self):
        return self._field("ended_at")

    @property
    def start_offset_ms(self):
        return self._field("start_offset_ms")

    @property
    def end_offset_ms(self):
        return self._field("end_offset_ms")

    @property
    def provider(self):
        return self._field("provider")

    @property
    def model_version(self):
        return self._field("model_version")

    @property
    def prompt_version(self):
        return self._field("prompt_version")

    @property
    def model_verified(self):
        return self._field("model_verified")

    @property
    def input_tokens(self):
        return self._field("input_tokens")

    @property
    def output_tokens(self):
        return self._field("output_tokens")

    @property
    def error_code(self):
        return self._field("error_code")

    @property
    def error_category(self):
        return self._field("error_category")

    @classmethod
    def from_event(cls, event):
        """冻结清洗后的事件；由 Tracer 提供不可覆盖的链路标识。"""
        row = sanitize_span(event)
        return cls(row.pop("trace_id"), row.pop("span_id"), row.pop("stage", "unknown"),
                   row.pop("schema_version"), row.pop("parent_span_id"), row.pop("status"),
                   row.pop("elapsed_ms"), row.pop("self_ms"),
                   tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in row.items()))

    def to_dict(self):
        """返回适合 JSON 编码的平铺副本。"""
        return dict(trace_id=self.trace_id, span_id=self.span_id, stage=self.stage,
                    schema_version=self.schema_version, parent_span_id=self.parent_span_id,
                    status=self.status, elapsed_ms=self.elapsed_ms, self_ms=self.self_ms,
                    **{k: list(v) if isinstance(v, tuple) else v for k, v in self.fields})
