"""请求级统计。只在实际提交候选语句或进入处理函数时增加底层调用数。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields
from time import perf_counter
from .errors import ResourceDenied, ResourceValidationError

_active = ContextVar("resource_operation", default=None)


@dataclass
class ResourceStats:
    requests: int = 0
    precheck_denied: int = 0
    driver_calls: int = 0
    handler_calls: int = 0
    successes: int = 0
    execution_denied: int = 0
    timeouts: int = 0
    errors: int = 0
    cache_hits: int = 0
    elapsed_ms: float = 0.0


def driver_call():
    """跳过初始化、PRAGMA 等非候选 SQL 语句。"""
    current = _active.get()
    if current is not None:
        current.driver_calls += 1


@contextmanager
def operation(state, name, event, *, hit=False):
    """单次增量写入已有 Span，累计值只保存在本次 RunState。"""
    delta = ResourceStats(requests=1, cache_hits=int(hit))
    token = _active.set(delta)
    started = perf_counter()
    try:
        yield delta
    except TimeoutError:
        delta.timeouts = 1
        raise
    except (ResourceDenied, ResourceValidationError):
        if delta.driver_calls or delta.handler_calls:
            delta.execution_denied = 1
        else:
            delta.precheck_denied = 1
        raise
    except Exception:
        delta.errors = 1
        raise
    else:
        delta.successes = int(not hit)
    finally:
        _active.reset(token)
        delta.elapsed_ms = (perf_counter() - started) * 1000
        event.update(resource_name=name, resource_type={"business_db": "sql", "probe_db": "probe",
                                                       "date_tools": "tool"}[name])
        stats = getattr(state, "resource_stats", {})
        total = stats.setdefault(name, ResourceStats())
        for field in fields(delta):
            key = field.name
            value = getattr(delta, key)
            setattr(total, key, getattr(total, key) + value)
            event["resource_" + key] = value
