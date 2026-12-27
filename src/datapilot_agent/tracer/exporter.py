"""以完成的调用链为单位增量追加，进度只随待释放记录保留。"""
from dataclasses import dataclass, field
import json
from pathlib import Path
from threading import RLock
from typing import Protocol

from .records import SpanRecord
from .summary import TraceSummary

# 串行化同进程所有追加，覆盖两种文件名指向同一路径的情况。
_WRITE_LOCK = RLock()


def summary_path(path):
    """为原始 JSONL 路径生成同目录汇总文件名。"""
    path = Path(path)
    stem = path.stem.removesuffix("-trace")
    return path.with_name("summary.jsonl" if path.stem == "trace" else f"{stem}-summary.jsonl")


@dataclass
class CompletedTrace:
    records: tuple[SpanRecord, ...]
    summary: TraceSummary
    written: set[Path] = field(default_factory=set)


class TraceExporter(Protocol):
    def export(self, trace: CompletedTrace) -> None:
        """接收一条完成链路。抛出异常时，调用方会重试提交同一链路。"""
        ...

    def flush(self) -> None:
        """刷新已接收的链路。抛出异常时，调用方会重试刷新。"""
        ...


class JsonlExporter:
    """同步写入独立 Span、Summary 文件。仅提供同进程内追加保证。"""

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.summary_path = summary_path(self.path)

    def export(self, trace: CompletedTrace):
        """重试时只追加尚未成功的文件，每个批次内用链路与阶段 ID 去重。"""
        with _WRITE_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path not in trace.written:
                unique = {(r.trace_id, r.span_id): r for r in trace.records}
                self._append(self.path, (r.to_dict() for r in unique.values()))
                trace.written.add(self.path)
            if self.summary_path not in trace.written:
                self._append(self.summary_path, [trace.summary])
                trace.written.add(self.summary_path)

    @staticmethod
    def _append(path, rows):
        data = "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows)
        payload = data.encode("utf8")
        # 无缓冲写，短写或同步失败只撤销本批次，避免重试拼接出半行。
        with path.open("ab", buffering=0) as stream:
            offset = stream.tell()
            try:
                if stream.write(payload) != len(payload):
                    raise OSError("写入不完整")
                stream.flush()
            except Exception:
                stream.truncate(offset)
                raise

    def flush(self):
        """每个文件追加完成即关闭，当前没有待刷新数据。"""
