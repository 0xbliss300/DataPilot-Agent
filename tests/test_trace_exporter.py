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
