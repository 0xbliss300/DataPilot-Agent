"""请求级统计。只在实际提交候选语句或进入处理函数时增加底层调用数。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, fields
from time import perf_counter
from types import MappingProxyType

from .errors import ResourceDenied, ResourceValidationError
from .types import ResourceType

_active = ContextVar("resource_operation", default=None)

# 只有公开的内置资源标识可以随 Span 导出。请求内统计允许其他资源。
BUSINESS_DB = "business_db"
PROBE_DB = "probe_db"
TRACE_RESOURCE_TYPES = MappingProxyType({
    BUSINESS_DB: ResourceType.SQL,
    PROBE_DB: ResourceType.PROBE,
    "date_tools": ResourceType.TOOL,
})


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

    def add(self, increments):
        """累计稀疏计数与毫秒耗时。缺失值不增加累计数。"""
        for field in fields(self):
            value = increments.get(field.name)
            if value is not None:
                setattr(self, field.name, getattr(self, field.name) + value)


# 仅把计数与耗时字段作为可导出的统计量，使用同一个字段映射读写 Span。
TRACE_RESOURCE_FIELDS = MappingProxyType({
    field.name: ("resource_" + field.name, field.type)
    for field in fields(ResourceStats) if field.type in (int, float)
})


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
        increments = asdict(delta)
        stats = getattr(state, "resource_stats", {})
        stats.setdefault(name, ResourceStats()).add(increments)
        if name in TRACE_RESOURCE_TYPES:
            event.update(resource_name=name, resource_type=TRACE_RESOURCE_TYPES[name].value)
            event.update({span_key: increments[key] for key, (span_key, _) in TRACE_RESOURCE_FIELDS.items()})
