"""时间与时区工具"""

from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Shanghai"


@lru_cache(maxsize=32)
def get_timezone(name: str) -> ZoneInfo:
    """按 IANA 名称加载时区，配置错误时给出可操作的提示"""
    name = (name or "").strip()
    if not name:
        raise ValueError("AIGFM_TIMEZONE 不能为空，请填写 IANA 时区名称（如 Asia/Shanghai）")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"无法加载时区 {name!r}：请确认它是有效的 IANA 时区名称（如 Asia/Shanghai），"
            "并已安装 tzdata 包（系统时区数据库缺失时用于回退）"
        ) from exc
    except ValueError as exc:
        raise ValueError(
            f"AIGFM_TIMEZONE={name!r} 不是有效的 IANA 时区名称（如 Asia/Shanghai）"
        ) from exc


def validate_timezone(name: str) -> str:
    """校验并规范化时区名称"""
    name = (name or "").strip()
    get_timezone(name)
    return name


def now_local(timezone_name: str) -> datetime:
    """返回指定时区的当前时间（带时区信息）"""
    return datetime.now(get_timezone(timezone_name))


def event_time(event: object, timezone_name: str) -> datetime:
    """优先使用 OneBot 事件自带的发送时间，缺失时回落到当前时间"""
    tz = get_timezone(timezone_name)
    raw_time = getattr(event, "time", None)
    if raw_time is not None:
        try:
            return datetime.fromtimestamp(int(raw_time), tz)
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    return datetime.now(tz)


def to_timezone(dt: datetime, timezone_name: str) -> datetime:
    """转换为配置时区；兼容外部传入的 naive datetime"""
    tz = get_timezone(timezone_name)
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def to_utc(dt: datetime, timezone_name: str) -> datetime:
    """比较和排序使用 UTC；naive datetime 仍按配置时区解释。"""
    return to_timezone(dt, timezone_name).astimezone(timezone.utc)


def seconds_between(later: datetime, earlier: datetime, timezone_name: str) -> float:
    """计算真实经过秒数，避免夏令时跳时/重复时刻和 naive/aware 混用问题。"""
    return (to_utc(later, timezone_name) - to_utc(earlier, timezone_name)).total_seconds()
