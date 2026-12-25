"""用单调时钟记录父子 Span，根结束后一次性发布冻结的追踪快照。"""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from threading import RLock
from time import monotonic
from uuid import uuid4

from .exporter import CompletedTrace, JsonlExporter, TraceExporter
from .records import ALLOWED_FIELDS, SCHEMA_VERSION, SpanRecord, sanitize_span
from .status import normalize_status
from .summary import build_summary

_LOG = logging.getLogger(__name__)


def _ms(seconds):
    return round(max(0, seconds) * 1000, 3)


def _self_ms(start, end, intervals):
    # 仅扣直接子阶段的区间并集，重叠和嵌套不会重复扣减。
    cursor, covered = start, 0
    for left, right in sorted(intervals):
        covered += max(0, min(end, right) - max(cursor, left))
        cursor = max(cursor, right)
    return _ms(end - start - covered)


@dataclass
class _Frame:
    identity: dict
    origin: float
    utc: datetime
    deadline: float | None
    budget_start: float
    records: list
    children: list = field(default_factory=list)

    def timing(self, start, end):
        # UTC 由同一根时间锚点换算，避免校时影响持续时间。
        def timestamp(seconds):
            return (self.utc + timedelta(seconds=seconds-self.origin)).isoformat().replace("+00:00", "Z")

        def remaining(at):
            return None if self.deadline is None else _ms(self.deadline - at)

        return dict(started_at=timestamp(start), ended_at=timestamp(end),
                    start_offset_ms=_ms(start - self.origin), end_offset_ms=_ms(end - self.origin),
                    elapsed_ms=_ms(end - start), self_ms=_self_ms(start, end, self.children),
                    budget_total_ms=remaining(self.budget_start),
                    budget_remaining_before_ms=remaining(start), budget_remaining_after_ms=remaining(end))


class Tracer:
    """每个根请求独立收集，跨轮通过 conv_id 关联。失败时按完整链路限制留存。"""

    def __init__(self, source="mock", *, clock=None, max_pending=1000, exporter: TraceExporter | None = None):
        if type(max_pending) is not int or max_pending <= 0:
            raise ValueError("max_pending 必须为正整数")
        self.source = source
        self.clock = clock or monotonic
        self.max_pending = max_pending
        self.exporter = exporter
        self._parent = ContextVar("parent", default=None)
        self._completed = deque()
        self._lock = RLock()

    @property
    def active(self):
        """当前上下文是否存在父阶段。"""
        return self._parent.get() is not None

    @property
    def records(self):
        """按结束顺序返回已完成链路中的冻结记录。"""
        with self._lock:
            return tuple(record for trace in self._completed for record in trace.records)

    @property
    def spans(self):
        """兼容既有字典读取，修改返回值不会污染导出。"""
        return [r.to_dict() for r in self.records]

    @property
    def summaries(self):
        """每条完成链路的独立汇总副本。"""
        with self._lock:
            return [deepcopy(trace.summary) for trace in self._completed]

    @contextmanager
    def span(self, request_id, stage, *, source=None, conv_id=None, agent=None, provider=None,
             model_version=None, prompt_version=None, budget=None, started_at=None, ended_at=None,
             **extra):
        """返回可补充事件。排队阶段可回填单调秒起止，业务异常原样抛出。"""
        parent = self._parent.get()
        now = self.clock()
        start = now if started_at is None else started_at
        source = source or provider or self.source
        identity = dict(schema_version=SCHEMA_VERSION, request_id=request_id, stage=stage,
                        trace_id=parent.identity["trace_id"] if parent else uuid4().hex,
                        parent_span_id=parent.identity["span_id"] if parent else None, span_id=uuid4().hex,
                        conv_id=parent.identity["conv_id"] if parent and conv_id is None else conv_id,
                        root_request_id=extra.get("root_request_id", parent.identity["root_request_id"]
                                                  if parent else request_id),
                        parent_request_id=extra.get("parent_request_id"))
        origin = parent.origin if parent else start
        utc = parent.utc if parent else datetime.now(timezone.utc) - timedelta(seconds=now - start)
        deadline = sanitize_span(extra).get("deadline", parent.deadline if parent else None)
        frame = _Frame(identity, origin, utc, budget.deadline if budget else deadline,
                       budget.started_at if budget else (parent.budget_start if parent else origin),
                       parent.records if parent else [])
        event = dict(status="success", agent=agent, source=source, provider=provider or source,
                     model_version=model_version, prompt_version=prompt_version)
        event.update(extra)
        event.update(identity)
        token = self._parent.set(frame)
        error = None
        try:
            yield event
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._parent.reset(token)
            end = max(start, self.clock() if ended_at is None else ended_at)
            event.update(identity)
            if "stage_timeout" in event and "stage_timeout_ms" not in event:
                timeout = event["stage_timeout"]
                if type(timeout) in (int, float):
                    event["stage_timeout_ms"] = _ms(timeout)
            normalize_status(event, error)
            event.update(frame.timing(start, end))
            frame.records.append(SpanRecord.from_event(event))
            if parent:
                parent.children.append((start, end))
            else:
                summary = build_summary([r.to_dict() for r in frame.records])
                with self._lock:
                    self._completed.append(CompletedTrace(tuple(frame.records), summary))

    def _resolve_exporter(self, target) -> TraceExporter:
        if hasattr(target, "export") and hasattr(target, "flush"):
            return target
        return JsonlExporter(target)

    def _write(self, target, *, release):
        with self._lock:
            written = 0
            try:
                exporter = self._resolve_exporter(target)
                for trace in self._completed:
                    exporter.export(trace)
                    exporter.flush()
                    written += 1
                return True
            except Exception:
                if release:
                    for _ in range(written):
                        self._completed.popleft()
                count = sum(len(t.records) for t in self._completed)
                dropped = 0
                while count > self.max_pending:
                    count -= len(self._completed.popleft().records)
                    dropped += 1
                _LOG.warning("追踪导出失败，保留 %d 条记录待重试，淘汰 %d 条链路", count, dropped)
                return False

    def export(self, path=None):
        """增量写入已完成链路，失败保留有界批次并返回 False。"""
        target = self.exporter if path is None else path
        if target is None:
            raise ValueError("未指定导出路径或 TraceExporter")
        return self._write(target, release=False)

    def release(self, path=None):
        """有路径或 exporter 时先导出，成功后释放。无参数直接释放完成链路，不影响活动请求。"""
        with self._lock:
            if path is not None and not self._write(path, release=True):
                return False
            self._completed.clear()
            return True
