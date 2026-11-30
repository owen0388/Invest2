"""时间规范工具。

铁律（承自工程总纲 3.3）：
* 所有落盘数据必须带 ``source`` 与 ``fetched_at``；
* 财务数据必须保留 ``ann_date`` / ``f_ann_date``（公告可得时间）；
* 历史行业成分必须保留 ``in_date`` / ``out_date``；
* 无法确定的时间一律写字符串 ``unknown``，**禁止猜测、禁止用当天日期填充**。

约定：
* ``fetched_at`` / ``recorded_at`` 统一为 UTC ISO8601（``2026-11-25T04:43:00Z``）；
* 交易日 / 会计期间使用 Tushare 原生紧凑格式 ``YYYYMMDD`` 另行存储，不做时区转换；
* 新闻 ``published_at`` 为东八区时间，转 ISO8601 带 ``+08:00`` 偏移。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

UNKNOWN = "unknown"

CN_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
UTC = timezone.utc

_DATE_FORMATS = ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d")


def now_utc() -> datetime:
    return datetime.now(tz=UTC)


def now_cn() -> datetime:
    return datetime.now(tz=CN_TZ)


def now_utc_iso() -> str:
    """当前 UTC 时间的 ISO8601 表示（秒级，``Z`` 结尾）。"""
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def now_cn_iso() -> str:
    return now_cn().isoformat(timespec="seconds")


def today_compact() -> str:
    return now_cn().strftime("%Y%m%d")


def to_compact_date(value: object, default: str = UNKNOWN) -> str:
    """把多种日期表示归一为 ``YYYYMMDD``；无法解析返回 ``default``。"""
    parsed = parse_date(value)
    return parsed.strftime("%Y%m%d") if parsed else default


def parse_date(value: object) -> date | None:
    if value in (None, "", UNKNOWN):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() == UNKNOWN:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text[: len(fmt) + 2] if fmt != "%Y%m%d" else text[:8], fmt).date()
        except ValueError:
            continue
    # 兜底：ISO 带时间
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def normalize_time(value: object, default: str = UNKNOWN) -> str:
    """把任意时间表示归一为 ISO8601；未知填 ``unknown``。

    支持 ``2026-11-25 11:30:08``（东财）、``2026-11-25T03:30:08+00:00``、
    ``20261125``（Tushare 交易日）等。
    """
    if value in (None, "", UNKNOWN):
        return default
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=CN_TZ)
        return dt.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()

    text = str(value).strip()
    if not text or text.lower() == UNKNOWN:
        return default

    # 纯 8 位紧凑日期
    if len(text) == 8 and text.isdigit():
        parsed = parse_date(text)
        return parsed.isoformat() if parsed else default

    # 纯日期（YYYY-MM-DD / YYYY/MM/DD）保持「日」粒度，不伪造 00:00 时刻
    if len(text) == 10 and text[4] in "-/" and text[7] in "-/":
        parsed = parse_date(text)
        return parsed.isoformat() if parsed else default

    normalized = text.replace("/", "-")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    for candidate in (normalized, normalized.replace(" ", "T", 1)):
        try:
            dt = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=CN_TZ)  # 东财等中文源默认东八区
        return dt.isoformat(timespec="seconds")
    return default


def is_known_time(value: object) -> bool:
    return normalize_time(value) != UNKNOWN


def days_between(start: object, end: object) -> int | None:
    a, b = parse_date(start), parse_date(end)
    if a is None or b is None:
        return None
    return (b - a).days


def shift_compact_days(compact: str, days: int) -> str:
    parsed = parse_date(compact)
    if parsed is None:
        raise ValueError(f"invalid compact date: {compact!r}")
    return (parsed + timedelta(days=days)).strftime("%Y%m%d")
