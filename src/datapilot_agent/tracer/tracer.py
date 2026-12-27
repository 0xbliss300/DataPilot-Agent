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
from weakref import ref

from .exporter import CompletedTrace, JsonlExporter, TraceExporter
from .records import ALLOWED_FIELDS, SCHEMA_VERSION, SpanRecord, sanitize_span
from .status import normalize_status
from .summary import build_summary

_LOG = logging.getLogger(__name__)
_DROP_WARNING_INTERVAL = 60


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


@dataclass
class _PendingTrace:
    trace: CompletedTrace
    exporters: dict = field(default_factory=dict)

    def write(self, exporter):
        if type(exporter) is JsonlExporter:
            exporter.export(self.trace)
            exporter.flush()
            return
        # 按实例身份区分目标。确认跟随队列条目，避免被自定义导出器持有的快照反向引用。
        self.exporters = {key: state for key, state in self.exporters.items() if state[0]() is not None}
        key = id(exporter)
        state = self.exporters.get(key)
        if state is None:
            try:
                target = ref(exporter)
            except TypeError:
                # 兼容无法弱引用的导出器，随链路释放其身份引用。
                target = lambda: exporter
            # 自定义导出器可以保留或修改收到的快照，不影响待导出队列。
            exporter.export(CompletedTrace(deepcopy(self.trace.records), deepcopy(self.trace.summary)))
            self.exporters[key] = (target, False)
        elif state[1]:
            return
        # 已接受的链路在刷新失败后只重试刷新。
        exporter.flush()
        self.exporters[key] = (self.exporters[key][0], True)


class Tracer:
    """独立收集每个根请求，跨轮通过 conv_id 关联，按记录数限制完整链路留存。"""

    def __init__(self, source="mock", *, clock=None, max_pending=1000, exporter: TraceExporter | None = None):
        if type(max_pending) is not int or max_pending <= 0:
            raise ValueError("max_pending 必须为正整数")
        self.source = source
        self.clock = clock or monotonic
        self.max_pending = max_pending
        self.exporter = exporter
        self._parent = ContextVar("parent", default=None)
        self._completed = deque()
        self._pending_records = 0
        self._dropped_traces = 0
        self._dropped_records = 0
        self._next_drop_warning = float("-inf")
        self._lock = RLock()
        self._export_lock = RLock()

    @property
    def active(self):
        """当前上下文是否存在父阶段。"""
        return self._parent.get() is not None

    @property
    def records(self):
        """按结束顺序返回已完成链路中的冻结记录。"""
        with self._lock:
            return tuple(record for pending in self._completed for record in pending.trace.records)

    @property
    def spans(self):
        """兼容既有字典读取，修改返回值不会污染导出。"""
        return [r.to_dict() for r in self.records]

    @property
    def summaries(self):
        """每条完成链路的独立汇总副本。"""
        with self._lock:
            return [deepcopy(pending.trace.summary) for pending in self._completed]

    @property
    def dropped_traces(self):
        """当前实例因容量丢弃的累计链路数。"""
        with self._lock:
            return self._dropped_traces

    @property
    def dropped_records(self):
        """当前实例因容量丢弃的累计 Span 记录数。"""
        with self._lock:
            return self._dropped_records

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
                self._publish(frame.records)

    def _publish(self, records):
        size = len(records)
        if size > self.max_pending:
            self._count_drops(1, size)
            return
        summary = build_summary([r.to_dict() for r in records])
        dropped = dropped_records = 0
        with self._lock:
            while self._pending_records + size > self.max_pending:
                dropped_records += self._discard_oldest()
                dropped += 1
            self._completed.append(_PendingTrace(CompletedTrace(tuple(records), summary)))
            self._pending_records += size
        if dropped:
            self._count_drops(dropped, dropped_records)

    def _count_drops(self, traces, records):
        # 计数保留全部淘汰，日志每分钟最多输出一次。
        with self._lock:
            self._dropped_traces += traces
            self._dropped_records += records
            now = monotonic()
            if now < self._next_drop_warning:
                return
            self._next_drop_warning = now + _DROP_WARNING_INTERVAL
            total_traces, total_records = self._dropped_traces, self._dropped_records
        _LOG.warning("追踪达到留存上限 %d，累计淘汰 %d 条链路（%d 条记录）",
                     self.max_pending, total_traces, total_records)

    def _discard_oldest(self):
        size = len(self._completed.popleft().trace.records)
        self._pending_records -= size
        return size

    def _resolve_exporter(self, target) -> TraceExporter:
        if hasattr(target, "export") and hasattr(target, "flush"):
            return target
        return JsonlExporter(target)

    def _write(self, target, *, release):
        # 只串行化导出。发布和内存释放可以在导出器执行 I/O 时继续。
        with self._export_lock:
            with self._lock:
                batch = tuple(self._completed)
            try:
                exporter = self._resolve_exporter(target)
                for pending in batch:
                    pending.write(exporter)
                    if release:
                        with self._lock:
                            # 淘汰或并发清空后，队首可能已属于其它快照。
                            if self._completed and self._completed[0] is pending:
                                self._discard_oldest()
                return True
            except Exception:
                with self._lock:
                    count = self._pending_records
                _LOG.warning("追踪导出失败，当前保留 %d 条记录", count)
                return False

    def export(self, path=None):
        """增量写入已完成链路，失败保留有界批次并返回 False。"""
        target = self.exporter if path is None else path
        if target is None:
            raise ValueError("未指定导出路径或 TraceExporter")
        return self._write(target, release=False)

    def release(self, path=None):
        """显式指定目标时先导出，再释放已确认链路。无参数直接释放完成链路。"""
        if path is not None:
            return self._write(path, release=True)
        with self._lock:
            self._completed.clear()
            self._pending_records = 0
        return True
