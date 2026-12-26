"""仅按业务时区和传入的参考时间计算自然月。"""
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .types import DateRange


def business_zone(timezone: str) -> ZoneInfo:
    """校验 IANA 时区名，不可用时抛出明确的配置错误。"""
    try:
        return ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError("业务时区无效，请配置有效的 IANA 时区并确认已安装 tzdata") from exc


def month_range(year: int, month: int) -> DateRange:
    """返回完整自然月的半开区间，非法年月抛 ValueError。"""
    start = date(year, month, 1)
    return DateRange(start, date(year + (month == 12), month % 12 + 1, 1))


def offset_month(period: DateRange, months: int) -> DateRange:
    """按月移动，避免按天减法造成跨闰月偏差。"""
    year, month = divmod(period.start.year * 12 + period.start.month - 1 + months, 12)
    return month_range(year, month + 1)


def relative_month(reference_date: date | datetime, timezone: str, months: int = 0) -> DateRange:
    """date 和无时区时间视为当地日期，有时区时间先换算后再偏移。"""
    zone = business_zone(timezone)
    if isinstance(reference_date, datetime) and reference_date.tzinfo:
        reference_date = reference_date.astimezone(zone)
    return offset_month(month_range(reference_date.year, reference_date.month), months)
