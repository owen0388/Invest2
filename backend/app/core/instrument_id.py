"""统一标的身份（``instrument_id``）生成与解析。

设计目标：无论数据来自 Tushare、东方财富还是自建主题，内部只认一个 ID，
供应商代码只作为 ``instrument_provider_mapping`` 的一行。

ID 形如 ``<type>:<exchange>:<symbol>``：

===========  ==================================  ==========================
类型          示例                                Tushare 原始代码
===========  ==================================  ==========================
stock        ``stock:SSE:600000``                ``600000.SH``
etf          ``etf:SSE:510300``                  ``510300.SH``
index        ``index:CSI:000300``                ``000300.SH``
sw           ``sw:SW:801010``                    ``801010.SI``
future       ``future:SHFE:CU2412``              ``CU2412.SHF``
theme        ``theme:USR:ai_compute``            自建（无供应商代码）
===========  ==================================  ==========================

规则：
* ``type`` 只用小写枚举；``exchange`` 统一大写；``symbol`` 统一大写并保留数字。
* ID 一经生成**不可变**，标的改名/改代码通过 ``instrument_aliases`` 与
  ``instrument_provider_mapping`` 记录，绝不重写历史 ID。
"""

from __future__ import annotations

import re
from typing import Literal

InstrumentType = Literal["stock", "etf", "index", "sw", "theme", "future"]

INSTRUMENT_TYPES: tuple[str, ...] = ("stock", "etf", "index", "sw", "theme", "future")

# Tushare 后缀 -> 标准交易所代码
TUSHARE_SUFFIX_TO_EXCHANGE: dict[str, str] = {
    "SH": "SSE",
    "SZ": "SZSE",
    "BJ": "BSE",
    "SI": "SW",      # 申万行业指数
    "CSI": "CSI",    # 中证指数
    "SHF": "SHFE",
    "DCE": "DCE",
    "ZCE": "CZCE",
    "CFX": "CFFEX",
    "INE": "INE",
    "GFE": "GFEX",
    "HKE": "HKEX",
    "HK": "HKEX",
}

UNKNOWN_EXCHANGE = "UNKNOWN"
_ID_PATTERN = re.compile(r"^[a-z]+:[A-Z0-9_]+:[A-Z0-9_.\-]+$")
_SLUG_PATTERN = re.compile(r"[^a-z0-9]+")


def _clean_symbol(symbol: str) -> str:
    cleaned = str(symbol).strip().upper()
    cleaned = cleaned.replace(" ", "")
    if not cleaned:
        raise ValueError("symbol must not be empty")
    return cleaned


def parse_ts_code(ts_code: str) -> tuple[str, str]:
    """``600000.SH`` -> ``("600000", "SSE")``；无后缀时交易所为 ``UNKNOWN``。"""
    text = str(ts_code).strip().upper()
    if not text:
        raise ValueError("ts_code must not be empty")
    if "." in text:
        symbol, suffix = text.rsplit(".", 1)
    else:
        symbol, suffix = text, ""
    exchange = TUSHARE_SUFFIX_TO_EXCHANGE.get(suffix, UNKNOWN_EXCHANGE if not suffix else suffix)
    return _clean_symbol(symbol), exchange


def build_instrument_id(instrument_type: str, exchange: str, symbol: str) -> str:
    itype = str(instrument_type).strip().lower()
    if itype not in INSTRUMENT_TYPES:
        raise ValueError(f"unsupported instrument_type: {instrument_type!r}")
    exch = (str(exchange).strip().upper() or UNKNOWN_EXCHANGE)
    return f"{itype}:{exch}:{_clean_symbol(symbol)}"


def instrument_id_from_tushare(ts_code: str, instrument_type: str) -> str:
    symbol, exchange = parse_ts_code(ts_code)
    return build_instrument_id(instrument_type, exchange, symbol)


def theme_instrument_id(name: str) -> str:
    slug = _SLUG_PATTERN.sub("_", str(name).strip().lower()).strip("_")
    if not slug:
        raise ValueError("theme name must contain at least one alphanumeric char")
    return build_instrument_id("theme", "USR", slug)


def validate_instrument_id(instrument_id: str) -> bool:
    if not isinstance(instrument_id, str) or not _ID_PATTERN.match(instrument_id):
        return False
    itype = instrument_id.split(":", 1)[0]
    return itype in INSTRUMENT_TYPES


def parse_instrument_id(instrument_id: str) -> tuple[str, str, str]:
    if not validate_instrument_id(instrument_id):
        raise ValueError(f"invalid instrument_id: {instrument_id!r}")
    itype, exchange, symbol = instrument_id.split(":", 2)
    return itype, exchange, symbol


def infer_exchange_from_symbol(symbol: str) -> str:
    """在缺少后缀时按 A 股代码规则推断交易所（仅用于新闻实体链接兜底）。"""
    s = _clean_symbol(symbol)
    if not s.isdigit() or len(s) != 6:
        return UNKNOWN_EXCHANGE
    if s[0] in "65" or s.startswith(("900", "688")):
        return "SSE"
    if s[0] in "0123" or s.startswith(("200", "300")):
        return "SZSE"
    if s[0] in "48" or s.startswith(("920",)):
        return "BSE"
    return UNKNOWN_EXCHANGE
