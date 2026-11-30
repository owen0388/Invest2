"""新闻数据契约与去重基元。

去重三把锁（任一命中即视为重复）：
1. ``news_id``  供应商稳定主键（东财 ``code``）；
2. ``source_url`` 归一化后的原文链接；
3. ``content_hash`` 标题+正文正文指纹（跨站转载、改标题转载的主要识别手段）。

``content_hash`` 计算前做：去空白、全角空格归一、英文小写、剔除常见
「【】」「（）」包装前缀噪声，保证同一稿件不同排版得到同一指纹。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.timeutil import UNKNOWN, normalize_time, now_utc_iso

_WHITESPACE = re.compile(r"\s+")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
_PUNCT_NOISE = re.compile(r"[【】\[\]（）()<>《》\"'“”‘’,，。.:：;；!！?？\-—_/\\|·]")


def normalize_text(text: str | None) -> str:
    """归一化文本用于指纹计算（不改变入库原文）。"""
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", str(text))
    value = _ZERO_WIDTH.sub("", value)
    value = _WHITESPACE.sub(" ", value).strip().lower()
    return value


def compute_content_hash(title: str | None, body: str | None) -> str:
    """标题 + 正文指纹；正文为空时仅用标题（仍可跨源去重）。"""
    payload = f"{normalize_text(title)}||{normalize_text(body)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def dedup_key(title: str | None, body: str | None) -> str:
    """轻量去重键（便于人读/日志），非唯一约束使用。"""
    return compute_content_hash(title, body)[:16]


class NewsInsertStatus(StrEnum):
    INSERTED = "inserted"
    DUPLICATE_ID = "duplicate_news_id"
    DUPLICATE_URL = "duplicate_source_url"
    DUPLICATE_HASH = "duplicate_content_hash"


class NewsCandidate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    news_id: str
    title: str
    source: str = "eastmoney"
    source_url: str = ""
    published_at: str = UNKNOWN
    event_time: str = UNKNOWN
    fetched_at: str = Field(default_factory=now_utc_iso)
    summary: str | None = None
    content_hash: str = ""
    duplicate_group_id: str | None = None
    related_stock: list[str] = Field(default_factory=list)
    related_sector: list[str] = Field(default_factory=list)
    related_theme: list[str] = Field(default_factory=list)
    event_type: str = "unknown"
    impact_direction: str = "unknown"
    impact_duration: str = "unknown"
    evidence_level: str = "media"
    confidence: float | None = None
    raw_path: str | None = None

    @field_validator("title")
    @classmethod
    def _title_required(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("news title must not be empty")
        return value.strip()

    @field_validator("published_at", "event_time", mode="before")
    @classmethod
    def _norm_time(cls, value: Any) -> str:
        return normalize_time(value)

    @field_validator("news_id")
    @classmethod
    def _news_id_required(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("news_id must not be empty")
        return value.strip()

    def model_post_init(self, _context: Any) -> None:  # noqa: D401
        if not self.content_hash:
            object.__setattr__(self, "content_hash", compute_content_hash(self.title, self.summary))
        if not self.event_time or self.event_time == UNKNOWN:
            object.__setattr__(self, "event_time", self.published_at)
