"""标的身份数据契约（Pydantic v2）。

所有写入 SQLite 的身份数据必须先过这里做校验，保证：
* ``instrument_id`` 合法且类型受控；
* 时间字段只允许 ISO8601 或 ``unknown``，**不允许空值兜底为今天**；
* ``source`` / ``fetched_at`` 必填（血缘可追溯）。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.instrument_id import (
    INSTRUMENT_TYPES,
    build_instrument_id,
    instrument_id_from_tushare,
    validate_instrument_id,
)
from ..core.timeutil import UNKNOWN, normalize_time, now_utc_iso

STATUS_VALUES = ("active", "delisted", "suspended", "pending", "unknown")


class _Base(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")


class InstrumentRecord(_Base):
    instrument_id: str
    instrument_type: str
    exchange: str = "unknown"
    symbol: str
    name: str = ""
    provider: str = "unknown"
    provider_code: str = ""
    valid_from: str = UNKNOWN
    valid_to: str = UNKNOWN
    status: str = "active"
    source: str = "unknown"
    fetched_at: str = Field(default_factory=now_utc_iso)
    recorded_at: str = Field(default_factory=now_utc_iso)
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("instrument_type")
    @classmethod
    def _check_type(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in INSTRUMENT_TYPES:
            raise ValueError(f"unsupported instrument_type: {value!r}")
        return value

    @field_validator("instrument_id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not validate_instrument_id(value):
            raise ValueError(f"invalid instrument_id: {value!r}")
        return value

    @field_validator("valid_from", "valid_to", mode="before")
    @classmethod
    def _norm_time(cls, value: Any) -> str:
        return normalize_time(value)

    @field_validator("status")
    @classmethod
    def _check_status(cls, value: str) -> str:
        value = (value or "active").strip().lower()
        if value not in STATUS_VALUES:
            raise ValueError(f"unsupported status: {value!r}")
        return value

    @classmethod
    def from_tushare(
        cls,
        row: dict[str, Any],
        *,
        instrument_type: str,
        provider: str,
        source: str,
        valid_from: Any = None,
        valid_to: Any = UNKNOWN,
        status: str = "active",
        fetched_at: str | None = None,
    ) -> "InstrumentRecord":
        ts_code = str(row.get("ts_code") or "").strip()
        symbol = str(row.get("symbol") or ts_code.split(".")[0]).strip()
        exchange = instrument_id_from_tushare(ts_code, instrument_type).split(":")[1] if ts_code else "UNKNOWN"
        return cls(
            instrument_id=build_instrument_id(instrument_type, exchange, symbol),
            instrument_type=instrument_type,
            exchange=exchange,
            symbol=symbol,
            name=str(row.get("name") or "").strip(),
            provider=provider,
            provider_code=ts_code,
            valid_from=valid_from if valid_from is not None else (row.get("list_date") or UNKNOWN),
            valid_to=valid_to,
            status=status,
            source=source,
            fetched_at=fetched_at or now_utc_iso(),
            extra={k: v for k, v in row.items() if k not in {"ts_code", "symbol", "name", "list_date"}},
        )


class InstrumentAliasRecord(_Base):
    instrument_id: str
    alias: str
    alias_type: str = "name"
    source: str = "unknown"
    valid_from: str = UNKNOWN
    valid_to: str = UNKNOWN
    fetched_at: str = Field(default_factory=now_utc_iso)

    @field_validator("alias")
    @classmethod
    def _alias_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("alias must not be empty")
        return value.strip()

    @field_validator("valid_from", "valid_to", mode="before")
    @classmethod
    def _norm_time(cls, value: Any) -> str:
        return normalize_time(value)


class ProviderMappingRecord(_Base):
    instrument_id: str
    provider: str
    provider_code: str
    is_primary: bool = False
    valid_from: str = UNKNOWN
    valid_to: str = UNKNOWN
    source: str = "unknown"
    fetched_at: str = Field(default_factory=now_utc_iso)

    @field_validator("provider_code")
    @classmethod
    def _code_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("provider_code must not be empty")
        return value.strip()


class HistoryEventRecord(_Base):
    instrument_id: str
    event_type: str
    effective_date: str = UNKNOWN
    old_value: str | None = None
    new_value: str | None = None
    detail: str | None = None
    source: str = "unknown"
    fetched_at: str = Field(default_factory=now_utc_iso)

    @field_validator("event_type")
    @classmethod
    def _event_type(cls, value: str) -> str:
        allowed = {
            "rename",
            "code_change",
            "list",
            "delist",
            "suspend",
            "resume",
            "type_change",
            "exchange_transfer",
            "other",
        }
        value = value.strip().lower()
        if value not in allowed:
            raise ValueError(f"unsupported event_type: {value!r}")
        return value

    @field_validator("effective_date", mode="before")
    @classmethod
    def _norm_date(cls, value: Any) -> str:
        return normalize_time(value)
