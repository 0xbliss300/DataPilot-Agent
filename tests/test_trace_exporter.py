"""同时覆盖双文件部分成功、重试、内存上限和多会话并发。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from datapilot_agent.tracer import Tracer
from datapilot_agent.tracer.exporter import summary_path


class ExportTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "web-trace.jsonl"

    def test_partial_retry(self):
        tracer = Tracer()
        with tracer.span("r", "request"):
            pass
        summary = summary_path(self.path)
        self.assertEqual(summary.name, "web-summary.jsonl")
        summary.mkdir()
        with self.assertLogs(level="WARNING"):
            self.assertFalse(tracer.release(self.path))
        summary.rmdir()
        self.assertTrue(tracer.export(self.path))
        self.assertTrue(tracer.release(self.path))
        self.assertEqual(tracer.summaries, [])
        for path in (self.path, summary):
            self.assertEqual(len(path.read_text(encoding="utf8").splitlines()), 1)

    def test_failure_retention(self):
        tracer = Tracer(max_pending=2)
        self.path.mkdir()
        with self.assertLogs(level="WARNING"):
            for _ in range(4):
                with self.assertRaisesRegex(ValueError, "business"):
                    try:
                        with tracer.span("r", "request"):
                            raise ValueError("business")
                    finally:
                        tracer.release(self.path)
        self.assertEqual(len(tracer.spans), 2)

    def test_short_write_rolls_back_only_partial_trace(self):
        tracer = Tracer()
        for request_id in ["first", "second"]:
            with tracer.span(request_id, "request"):
                pass
        original = Path.open

        def short_write(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if path == self.path.resolve() and stream.tell():
                write = stream.write
                stream.write = lambda data: write(data[:5])
            return stream

        with patch.object(Path, "open", short_write), self.assertLogs(level="WARNING"):
            self.assertFalse(tracer.release(self.path))
        self.assertEqual([s["request_id"] for s in tracer.spans], ["second"])
        self.assertTrue(tracer.release(self.path))
        lines = self.path.read_text(encoding="utf8").splitlines()
        self.assertEqual([json.loads(line)["request_id"] for line in lines], ["first", "second"])

    def test_concurrent_append(self):
        def write(i):
            tracer = Tracer()
            with tracer.span(str(i), "request"):
                pass
            self.assertTrue(tracer.release(self.path))
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(write, range(16)))
        for path in (self.path, summary_path(self.path)):
            rows = path.read_text(encoding="utf8").splitlines()
            self.assertEqual(len({json.loads(row)["trace_id"] for row in rows}), 16)

    def test_custom_exporter_injection_and_retry(self):
        class MemoryExporter:
            def __init__(self, fail_times=0):
                self.fail_times = fail_times
                self.exported = []
                self.flushed = 0

            def export(self, trace):
                if self.fail_times > 0:
                    self.fail_times -= 1
                    raise RuntimeError("boom")
                self.exported.append(trace)

            def flush(self):
                self.flushed += 1

        exporter = MemoryExporter(fail_times=1)
        tracer = Tracer(max_pending=2, exporter=exporter)
        with tracer.span("r1", "request"):
            pass
        # 默认 exporter 失败时保留链路等待重试
        with self.assertLogs(level="WARNING"):
            self.assertFalse(tracer.export())
        self.assertEqual(len(tracer.spans), 1)
        # 重试成功
        self.assertTrue(tracer.export())
        self.assertEqual(len(exporter.exported), 1)
        self.assertEqual(exporter.flushed, 1)
        # 无参 release() 保持仅释放内存语义，不再次调用 exporter
        self.assertTrue(tracer.release())
        self.assertEqual(len(exporter.exported), 1)
        self.assertEqual(tracer.spans, [])

        # 显式传入自定义 exporter 时，导出成功后释放
        with tracer.span("r2", "request"):
            pass
        self.assertTrue(tracer.release(exporter))
        self.assertEqual(len(exporter.exported), 2)
        self.assertEqual(exporter.flushed, 2)
        self.assertEqual(tracer.spans, [])

        # 失败超过 max_pending 时按链路淘汰
        always_fail = MemoryExporter(fail_times=10)
        bounded = Tracer(max_pending=2)
        with self.assertLogs(level="WARNING"):
            for i in range(4):
                with bounded.span(f"req-{i}", "request"):
                    pass
                self.assertFalse(bounded.release(always_fail))
        self.assertEqual(len(bounded.spans), 2)
