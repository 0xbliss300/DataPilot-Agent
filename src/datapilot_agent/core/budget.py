"""只保存单调时钟时间戳，避免回调、计时器等可变对象进入请求快照。"""
from dataclasses import dataclass, replace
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

    @staticmethod
    def validate_timeout(timeout_seconds):
        """校验可选总时长，None 表示不限时，其他值须为有限正数（秒）。"""
        if timeout_seconds is not None and _finite(timeout_seconds) <= 0:
            raise ValueError("请求时长必须为正数")

    @classmethod
    def create(cls, timeout_seconds=None, *, now=None, deadline=None):
        """按秒创建预算，外部绝对截止时间只能收紧限制；非法时长抛 ValueError。"""
        start = monotonic() if now is None else _finite(now)
        if deadline is not None:
            _finite(deadline)
        cls.validate_timeout(timeout_seconds)
        if timeout_seconds is not None:
            end = start + timeout_seconds
            deadline = end if deadline is None else min(end, deadline)
        return cls(start, deadline)

    def with_deadline(self, deadline):
        """收紧绝对截止时间，沿用排队计时；传入更晚时间抛 ValueError。"""
        deadline = _finite(deadline)
        if self.deadline is not None and deadline > self.deadline:
            raise ValueError("子请求不可延长截止时间")
        return replace(self, deadline=deadline)

    def require_within(self, timeout_seconds, *, now, deadline=None):
        """验证外部预算与当前单调时钟和限制相容，不在此处处理到期。"""
        now = _finite(now)
        if self.started_at > now or (self.queue_ended_at is not None and self.queue_ended_at > now):
            raise ValueError("预算时间戳不得晚于当前时间")
        self.validate_timeout(timeout_seconds)
        if timeout_seconds is not None and (
            self.deadline is None or self.deadline > self.started_at + timeout_seconds
        ):
            raise ValueError("传入的总预算与会话限制冲突")
        if deadline is not None and (self.deadline is None or _finite(deadline) < self.deadline):
            raise ValueError("已装配的请求请先在上下文中收紧截止时间")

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
