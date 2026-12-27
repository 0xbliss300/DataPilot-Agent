"""验证完成链路的容量、导出确认和并发释放。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest

from datapilot_agent.tracer import Tracer


class MemoryExporter:
    def __init__(self, *, fail_request=None, fail_flush=False):
        self.requests = []
        self.fail_request = fail_request
        self.fail_flush = fail_flush

    def export(self, trace):
        request = trace.records[-1].request_id
        if request == self.fail_request:
            raise OSError("export failed")
        self.requests.append(request)

    def flush(self):
        if self.fail_flush:
            raise OSError("flush failed")


class TraceRetentionTest(unittest.TestCase):
    def publish(self, tracer, request, children=0):
        with tracer.span(request, "request"):
            for _ in range(children):
                with tracer.span(request, "child"):
                    pass

    def test_completion_enforces_capacity_by_whole_trace(self):
        tracer = Tracer(max_pending=3)
        self.publish(tracer, "old", children=1)
        with self.assertLogs(level="WARNING"):
            self.publish(tracer, "new", children=1)
        self.assertEqual([record.request_id for record in tracer.records], ["new", "new"])
        with self.assertNoLogs(level="WARNING"):
            self.publish(tracer, "oversized", children=3)
        self.assertEqual([record.request_id for record in tracer.records], ["new", "new"])

        self.assertEqual(tracer.dropped_traces, 2)
        self.assertEqual(tracer.dropped_records, 6)
        self.assertTrue(tracer.release())
        self.assertEqual(tracer.dropped_traces, 2)
        self.assertEqual(tracer.dropped_records, 6)

    def test_custom_exporter_receives_isolated_snapshot(self):
        class MutatingExporter(MemoryExporter):
            def export(self, trace):
                trace.summary.clear()
                trace.records = ()
                trace.written.add("malicious")

        tracer = Tracer(max_pending=2)
        self.publish(tracer, "first", children=1)
        summary = tracer.summaries
        self.assertTrue(tracer.export(MutatingExporter()))
        self.assertEqual([record.request_id for record in tracer.records], ["first", "first"])
        self.assertEqual(tracer.summaries, summary)

        class CheckingExporter(MemoryExporter):
            def export(self, trace):
                if trace.written:
                    raise AssertionError("checkpoint leaked")
                super().export(trace)

        other = CheckingExporter()
        self.assertTrue(tracer.export(other))
        self.assertEqual(other.requests, ["first"])
        with self.assertLogs(level="WARNING"):
            self.publish(tracer, "second")
        self.assertEqual([record.request_id for record in tracer.records], ["second"])
        self.assertEqual(tracer.dropped_records, 2)

    def test_export_retry_skips_successful_prefix_for_each_target(self):
        exporter = MemoryExporter(fail_request="second")
        tracer = Tracer(exporter=exporter)
        self.publish(tracer, "first")
        self.publish(tracer, "second")
        with self.assertLogs(level="WARNING"):
            self.assertFalse(tracer.export())
        other = MemoryExporter()
        self.assertTrue(tracer.export(other))
        exporter.fail_request = None
        self.assertTrue(tracer.export())
        self.assertTrue(tracer.release(exporter))
        self.assertEqual(exporter.requests, ["first", "second"])
        self.assertEqual(other.requests, ["first", "second"])
        self.assertEqual(tracer.records, ())

    def test_flush_retry_does_not_resubmit_trace(self):
        exporter = MemoryExporter(fail_flush=True)
        tracer = Tracer(exporter=exporter)
        self.publish(tracer, "first")
        with self.assertLogs(level="WARNING"):
            self.assertFalse(tracer.release(exporter))
        exporter.fail_flush = False
        self.assertTrue(tracer.release(exporter))
        self.assertEqual(exporter.requests, ["first"])

    def test_release_keeps_trace_published_during_export(self):
        started = Event()
        resume = Event()

        class BlockingExporter(MemoryExporter):
            def export(self, trace):
                started.set()
                if not resume.wait(5):
                    raise TimeoutError("export did not resume")
                super().export(trace)

        tracer = Tracer()
        exporter = BlockingExporter()
        self.publish(tracer, "first")
        with ThreadPoolExecutor(2) as pool:
            released = pool.submit(tracer.release, exporter)
            try:
                self.assertTrue(started.wait(5))
                pool.submit(self.publish, tracer, "second").result(timeout=2)
            finally:
                resume.set()
            self.assertTrue(released.result(timeout=5))
        self.assertEqual(exporter.requests, ["first"])
        self.assertEqual([record.request_id for record in tracer.records], ["second"])
