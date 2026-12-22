from contextlib import contextmanager
from contextvars import ContextVar
import json
from time import perf_counter
from uuid import uuid4


class Tracer:
    """只记录运行元数据。每次请求创建独立根节点，即使请求编号被回放。"""

    def __init__(self, source="mock"):
        self.source = source
        self.spans = []
        self._parent = ContextVar("parent", default=None)
        self._offsets = {}

    @contextmanager
    def span(self, request_id, stage, *, source=None):
        """返回可补充状态的事件，异常时仅保存异常类别。"""
        parent = self._parent.get()
        event = dict(request_id=request_id, source=source or self.source, stage=stage,
                     trace_id=parent["trace_id"] if parent else uuid4().hex,
                     parent_span_id=parent["span_id"] if parent else None,
                     span_id=uuid4().hex, status="success")
        token = self._parent.set(event)
        start = perf_counter()
        try:
            yield event
        except BaseException as exc:
            if event["status"] == "success":
                event["status"] = "failed"
            event.setdefault("error_code", type(exc).__name__)
            raise
        finally:
            self._parent.reset(token)
            event["ok"] = event["status"] == "success"
            event["elapsed_ms"] = round((perf_counter() - start) * 1000, 3)
            self.spans.append(event)

    def export(self, path):
        """按文件增量写 JSONL，重复调用跳过已写入的 Span。"""
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf8") as f:
            for event in self.spans[self._offsets.get(path, 0):]:
                print(json.dumps(event), file=f)
                self._offsets[path] = self._offsets.get(path, 0) + 1
