"""全链路脱敏追踪。按单调时钟记录父子 Span，支持增量导出与外层释放。"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

# 仅允许公开的运行元数据落盘，严禁记录 API Key、原始问题、完整 SQL、结果行或未清洗异常。
ALLOWED_FIELDS = frozenset({
    "conv_id",
    "request_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "stage",
    "agent",
    "source",
    "provider",
    "model_version",
    "prompt_version",
    "attempt",
    "candidate_id",
    "status",
    "ok",
    "error_code",
    "elapsed_ms",
    "cache_hit",
    "input_tokens",
    "output_tokens",
    "max_attempts",
    "sql_timeout",
    "max_rows",
    "strategy",
    "risk_threshold",
    "verdict",
    "risk",
    "tags",
    "tool_name",
    "main_calls",
    "replans",
    "tool_calls",
    "llm_calls",
    "sql_calls",
    "probe_calls",
    "cache_hits",
    "stop_reason",
})


class Tracer:
    """只记录脱敏运行元数据。每次顶层请求创建独立根 Span，跨轮通过 conv_id 关联。"""

    def __init__(self, source="mock", *, clock=None):
        self.source = source
        self.clock = clock or perf_counter
        self.spans = []
        self._parent = ContextVar("parent", default=None)
        self._offsets = {}
        self._base = 0

    @property
    def active(self) -> bool:
        """当前上下文中是否已存在外层父 Span。"""
        return self._parent.get() is not None

    @contextmanager
    def span(
        self,
        request_id,
        stage,
        *,
        source=None,
        conv_id=None,
        agent=None,
        provider=None,
        model_version=None,
        prompt_version=None,
        **extra,
    ):
        """返回可补充状态的脱敏事件；异常时仅保存错误分类，不写原始异常消息。"""
        parent = self._parent.get()
        resolved_source = source or provider or self.source
        resolved_provider = provider or resolved_source
        event = dict(
            conv_id=conv_id if conv_id is not None else (parent.get("conv_id") if parent else None),
            request_id=request_id,
            source=resolved_source,
            provider=resolved_provider,
            stage=stage,
            agent=agent,
            model_version=model_version,
            prompt_version=prompt_version,
            trace_id=parent["trace_id"] if parent else uuid4().hex,
            parent_span_id=parent["span_id"] if parent else None,
            span_id=uuid4().hex,
            status="success",
        )
        for key, value in extra.items():
            if key in ALLOWED_FIELDS:
                event[key] = value
        token = self._parent.set(event)
        start = self.clock()
        try:
            yield event
        except BaseException as exc:
            if event.get("status", "success") == "success":
                event["status"] = "failed"
            event.setdefault("error_code", type(exc).__name__)
            raise
        finally:
            self._parent.reset(token)
            event["ok"] = event.get("status") == "success"
            event["elapsed_ms"] = round(max(0.0, (self.clock() - start) * 1000), 3)
            sanitized = {k: v for k, v in event.items() if k in ALLOWED_FIELDS}
            self.spans.append(sanitized)

    def export(self, path):
        """按文件增量追加 JSONL，重复导出跳过已写入的 Span。"""
        path = Path(path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        start = max(0, self._offsets.get(path, 0) - self._base)
        with path.open("a", encoding="utf8") as f:
            for event in self.spans[start:]:
                clean = {k: v for k, v in event.items() if k in ALLOWED_FIELDS}
                print(json.dumps(clean, ensure_ascii=False), file=f)
        self._offsets[path] = self._base + len(self.spans)

    def release(self, path=None):
        """由外层请求统一导出并释放内存中的 Span，保持后续增量导出不重不漏。"""
        if path is not None:
            self.export(path)
        self._base += len(self.spans)
        self.spans.clear()
