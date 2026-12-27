"""可信同步工具。只接受显式注册的处理函数与扁平标量参数。"""
from dataclasses import dataclass, fields, is_dataclass
from datetime import date
import math
import re
from typing import Callable, get_type_hints

from .errors import ResourceAlreadyRegistered, ResourceDenied, ResourceExecutionError, ResourceValidationError
from .policy import ResourcePolicy
from .stats import operation
from .types import ResourceInfo, ResourceType


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_type: type
    output_type: type
    handler: Callable


def _validate(cls, values):
    """严格区分 bool 与 int，不允许额外键、隐式转换或非有限浮点数。"""
    hints = get_type_hints(cls)
    if type(values) is not dict or values.keys() != {f.name for f in fields(cls)}:
        raise ResourceValidationError("参数字段错误")
    for key, value in values.items():
        if type(value) is not hints[key] or (type(value) is float and not math.isfinite(value)):
            raise ResourceValidationError("参数类型错误")


class ToolResource:
    info = ResourceInfo("date_tools", ResourceType.TOOL, "受控本地工具")

    def __init__(self, policy: ResourcePolicy):
        self._policy = policy
        self._specs = {}
        self._frozen = False

    @property
    def policy(self):
        return self._policy

    @policy.setter
    def policy(self, policy: ResourcePolicy):
        if self._frozen:
            raise ResourceDenied("工具集已冻结")
        self._policy = policy

    def register(self, spec: ToolSpec):
        """在可信组装阶段注册。输入输出均为带标量字段的 dataclass。"""
        if self._frozen:
            raise ResourceDenied("工具集已冻结")
        if not spec.name.isidentifier() or not callable(spec.handler):
            raise ResourceValidationError("工具定义无效")
        if spec.name in self._specs:
            raise ResourceAlreadyRegistered("工具已注册")
        for cls in (spec.input_type, spec.output_type):
            if not isinstance(cls, type) or not is_dataclass(cls):
                raise ResourceValidationError("工具参数必须为数据类")
            hints = get_type_hints(cls)
            if any(hints.get(f.name) not in (str, int, float, bool) for f in fields(cls)):
                raise ResourceValidationError("只支持标量参数")
        self._specs[spec.name] = spec

    def freeze(self):
        self._frozen = True

    def list_tools(self):
        return tuple(k for k in self._specs if k in self.policy.allowed_tools)

    def describe(self, name):
        """描述只返回公开元数据，不暴露处理函数。"""
        if type(name) is not str or name not in self.list_tools():
            raise ResourceDenied("工具未获授权")
        spec = self._specs[name]
        return dict(name=name, description=spec.description,
                    parameters={k: t.__name__ for k, t in get_type_hints(spec.input_type).items()})

    def invoke(self, name, arguments, context, *, state=None, event=None, clock=None):
        """同步检查总预算，处理函数须可信且快速，不能强制抢占阻塞调用。"""
        def check():
            context.budget.check(clock() if clock else None)

        with operation(state, self.info.name, event if event is not None else {}) as counts:
            if not self._frozen or type(name) is not str or name not in self.list_tools():
                raise ResourceDenied("工具未获授权")
            check()
            spec = self._specs[name]
            _validate(spec.input_type, arguments)
            try:
                payload = spec.input_type(**arguments)
            except (TypeError, ValueError, OverflowError):
                raise ResourceValidationError("工具参数范围错误") from None
            check()
            counts.handler_calls += 1
            try:
                result = spec.handler(payload)
                check()
                if type(result) is not spec.output_type:
                    raise TypeError
                _validate(spec.output_type, {f.name: getattr(result, f.name) for f in fields(result)})
                return result
            except TimeoutError:
                raise
            except Exception:
                raise ResourceExecutionError("工具执行或返回值异常") from None


@dataclass(frozen=True)
class MonthOffsetInput:
    month: str
    offset: int

    def __post_init__(self):
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", self.month) or abs(self.offset) > 1200:
            raise ValueError
        start = date.fromisoformat(self.month + "-01")
        if not 0 <= (start.year - 1) * 12 + start.month - 1 + self.offset < 9999 * 12:
            raise ValueError


@dataclass(frozen=True)
class MonthOffsetResult:
    month: str


def month_offset(payload):
    """在有效日历内偏移月份，支持跨年。"""
    start = date.fromisoformat(payload.month + "-01")
    year, month = divmod(start.year * 12 + start.month - 1 + payload.offset, 12)
    return MonthOffsetResult(f"{year:04d}-{month + 1:02d}")


def date_tools(policy=None):
    """离线示例仅授权月份偏移。"""
    tools = ToolResource(policy or ResourcePolicy(allowed_tools={"month_offset"}))
    tools.register(ToolSpec("month_offset", "计算月份偏移", MonthOffsetInput, MonthOffsetResult, month_offset))
    tools.freeze()
    return tools
