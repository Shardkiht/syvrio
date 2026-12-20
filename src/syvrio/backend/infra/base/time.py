"""绝对时间戳的 UTC 存储和解析。"""

from datetime import UTC, date, datetime, tzinfo


def utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Timestamp requires an explicit UTC offset")
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("Timestamp is outside the UTC datetime range") from exc


def _parse_aware(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Timestamp must be an ISO 8601 string")
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("Timestamp requires an explicit UTC offset")
    return moment


def parse_timestamp(value: str) -> datetime:
    return _as_utc(_parse_aware(value))


def timestamp_calendar_date(value: str) -> date:
    """根据来源消息明确提供的时区偏移量求取日历日期。"""
    return _parse_aware(value).date()


def local_timestamp(value: str) -> str:
    """为提示词和相对日期计算提供明确的本地时区偏移。"""
    return parse_timestamp(value).astimezone().isoformat()


def serialize_timestamp(value: datetime) -> str:
    return _as_utc(value).isoformat()


def utc_timestamp() -> str:
    return serialize_timestamp(utc_now().replace(microsecond=0))


_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def format_local_timestamp(
    value: str | None, pattern: str = "%Y-%m-%d %H:%M", *, zone: tzinfo | None = None
) -> str:
    return parse_timestamp(value).astimezone(zone).strftime(pattern) if value else ""


def format_prompt_timestamp(
    value: str | datetime | None = None, *, zone: tzinfo | None = None
) -> str:
    """生成纯 ASCII 英文标准时间头，精度到分钟，不依赖系统 locale 或 tzdata。"""
    if value is None:
        moment = utc_now().astimezone(zone)
    elif isinstance(value, datetime):
        moment = _as_utc(value).astimezone(zone)
    else:
        moment = parse_timestamp(value).astimezone(zone)
    offset = moment.utcoffset()
    if offset is None:
        tz_label = "UTC+00:00"
    else:
        total_minutes = int(offset.total_seconds() // 60)
        sign = "+" if total_minutes >= 0 else "-"
        hours, minutes = divmod(abs(total_minutes), 60)
        tz_label = f"UTC{sign}{hours:02d}:{minutes:02d}"
    weekday = _WEEKDAYS[moment.weekday()]
    return f"[{moment.strftime('%Y-%m-%d %H:%M')} {weekday} {tz_label}]"
