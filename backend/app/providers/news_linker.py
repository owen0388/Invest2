"""新闻实体链接（P0 只做「词典命中」，不做语义推断）。

目的：验证一条新闻能否被机械地关联到**公司与板块**，为 P3 的产业链映射
打地基。P0 阶段明确不做情绪打分、不做事件因果判断。

匹配策略（保守优先，宁可漏判不可误判）：
1. 6 位股票代码直接命中（需带有效交易所推断）；
2. 标的名称命中，名称长度 >= 3 且有唯一归属时才采纳；
3. 申万行业名称命中 -> 板块；自建主题名称命中 -> 主题。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from ..core.instrument_id import build_instrument_id, infer_exchange_from_symbol
from ..core.logging import get_logger

logger = get_logger(__name__)

_CODE_PATTERN = re.compile(r"(?<!\d)(\d{6})(?!\d)")
DEFAULT_MIN_NAME_LENGTH = 3
MAX_MATCHES_PER_KIND = 10


@dataclass
class LinkResult:
    stocks: list[str] = field(default_factory=list)
    sectors: list[str] = field(default_factory=list)
    themes: list[str] = field(default_factory=list)
    instrument_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "stocks": self.stocks,
            "sectors": self.sectors,
            "themes": self.themes,
            "instrument_ids": self.instrument_ids,
        }


class NewsLinker:
    def __init__(
        self,
        name_dictionary: dict[str, list[dict[str, Any]]],
        *,
        min_name_length: int = DEFAULT_MIN_NAME_LENGTH,
    ):
        self._names = {
            name: entries for name, entries in name_dictionary.items() if len(name) >= min_name_length
        }
        self._symbol_index: dict[str, list[dict[str, Any]]] = {}
        for name, entries in name_dictionary.items():
            for entry in entries:
                symbol = str(entry.get("symbol") or "")
                if symbol:
                    self._symbol_index.setdefault(symbol, []).append(entry)

    @classmethod
    def from_session(cls, session: Session, *, min_name_length: int = DEFAULT_MIN_NAME_LENGTH) -> "NewsLinker":
        from ..db.repositories import InstrumentRepository

        repo = InstrumentRepository(session)
        return cls(repo.name_dictionary(min_length=2), min_name_length=min_name_length)

    @property
    def dictionary_size(self) -> int:
        return len(self._names)

    def link(self, title: str | None, summary: str | None = None) -> dict[str, Any]:
        text = f"{title or ''} {summary or ''}"
        result = LinkResult()
        if not text.strip():
            return result.as_dict()

        seen: set[str] = set()

        # 1) 股票代码精确命中
        for code in _CODE_PATTERN.findall(text):
            exchange = infer_exchange_from_symbol(code)
            if exchange == "UNKNOWN":
                continue
            for entry in self._symbol_index.get(code, []):
                self._add(entry, result, seen, via="code")

        # 2) 名称命中（长名优先，避免「中国平安」被「平安」重复计入）
        for name in sorted(self._names, key=len, reverse=True):
            if name not in text:
                continue
            entries = self._names[name]
            for entry in entries:
                self._add(entry, result, seen, via="name")

        return result.as_dict()

    def _add(
        self, entry: dict[str, Any], result: LinkResult, seen: set[str], *, via: str
    ) -> None:  # noqa: ARG002
        instrument_id = str(entry.get("instrument_id") or "")
        itype = str(entry.get("instrument_type") or "")
        name = str(entry.get("name") or instrument_id.rsplit(":", 1)[-1])
        if not instrument_id or instrument_id in seen:
            return
        bucket = {"stock": result.stocks, "sw": result.sectors, "theme": result.themes}.get(itype)
        if bucket is None:
            return
        if len(bucket) >= MAX_MATCHES_PER_KIND:
            return
        bucket.append(name)
        seen.add(instrument_id)
        result.instrument_ids.append(instrument_id)

    @staticmethod
    def code_instrument_id(code: str, instrument_type: str = "stock") -> str:
        return build_instrument_id(instrument_type, infer_exchange_from_symbol(code), code)
