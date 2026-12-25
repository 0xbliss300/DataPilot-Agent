"""只保存单调时钟时间戳，避免回调、计时器等可变对象进入请求快照。"""
from dataclasses import dataclass
from sys import float_info
from time import monotonic


def _finite(value):
    if type(value) not in (int, float) or not -float_info.max <= value <= float_info.max:
        raise ValueError("时间必须为有限数值")
    return value


@dataclass(frozen=True)
class TimeBudget:
    started_at: float
    deadline: float | None = None
    queue_ended_at: float | None = None

    def __post_init__(self):
        _finite(self.started_at)
        if self.queue_ended_at is not None and _finite(self.queue_ended_at) < self.started_at:
            raise ValueError("排队结束时间不得早于请求开始")
        # 允许传入已经到期的外部截止时间，执行前统一由 check 拦截。
        if self.deadline is not None:
            _finite(self.deadline)

    @classmethod
    def create(cls, timeout_seconds=None, *, now=None, deadline=None):
        """按秒创建预算，外部绝对截止时间只能收紧限制；非法时长抛 ValueError。"""
        start = monotonic() if now is None else _finite(now)
        if deadline is not None:
            _finite(deadline)
        if timeout_seconds is not None:
            if _finite(timeout_seconds) <= 0:
                raise ValueError("请求时长必须为正数")
            end = start + timeout_seconds
            deadline = end if deadline is None else min(end, deadline)
        return cls(start, deadline)

    def remaining_seconds(self, now=None):
        """返回剩余秒数，负数表示逾期，None 表示无总时限。"""
        if self.deadline is None:
            return None
        return self.deadline - (monotonic() if now is None else _finite(now))

    def check(self, now=None):
        """到达截止时间抛 TimeoutError，否则返回剩余秒数或 None。"""
        remaining = self.remaining_seconds(now)
        if remaining is not None and remaining <= 0:
            raise TimeoutError("请求总时间预算已耗尽")
        return remaining

    def stage_timeout(self, cap, now=None):
        """返回阶段可用秒数；上限非法抛 ValueError，耗尽抛 TimeoutError。"""
        if _finite(cap) <= 0:
            raise ValueError("阶段超时上限必须为有限正数")
        remaining = self.check(now)
        return cap if remaining is None else min(cap, remaining)
