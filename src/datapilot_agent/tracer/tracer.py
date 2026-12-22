from contextlib import contextmanager
import json
from time import perf_counter


class Tracer:
    def __init__(self, source="mock"):
        self.source = source
        self.spans = []

    @contextmanager
    def span(self, request_id, stage):
        start = perf_counter()
        ok = False
        try:
            yield
            ok = True
        finally:
            self.spans.append(dict(request_id=request_id, source=self.source, stage=stage, ok=ok,
                                   elapsed_ms=round((perf_counter()-start)*1000, 3)))

    def export(self, path):
        with path.open("a", encoding="utf8") as f:
            for span in self.spans:
                print(json.dumps(span), file=f)
