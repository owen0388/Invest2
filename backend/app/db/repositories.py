"""仓储层：把 Pydantic 契约落到 SQLite。

设计原则：所有写库动作集中在此，脚本/服务只调用仓储方法，便于统一做
幂等、去重、血缘补全。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..schemas.instrument import (
    HistoryEventRecord,
    InstrumentAliasRecord,
    InstrumentRecord,
    ProviderMappingRecord,
)
from ..schemas.news import NewsCandidate, NewsInsertStatus
from .models import (
    IngestionRun,
    InstrumentAlias,
    InstrumentHistory,
    InstrumentMaster,
    InstrumentProviderMapping,
    NewsArticle,
)

logger = get_logger(__name__)


class InstrumentRepository:
    """四表读写的唯一入口。"""

    def __init__(self, session: Session):
        self.session = session

    # ---------------------------------------------------------------- master
    def get(self, instrument_id: str) -> InstrumentMaster | None:
        return self.session.get(InstrumentMaster, instrument_id)

    def upsert(self, record: InstrumentRecord) -> str:
        obj = self.session.get(InstrumentMaster, record.instrument_id)
        now = now_utc_iso()
        if obj is None:
            obj = InstrumentMaster(
                instrument_id=record.instrument_id,
                instrument_type=record.instrument_type,
                exchange=record.exchange,
                symbol=record.symbol,
                name=record.name,
                provider=record.provider,
                provider_code=record.provider_code,
                valid_from=record.valid_from,
                valid_to=record.valid_to,
                status=record.status,
                source=record.source,
                fetched_at=record.fetched_at,
                recorded_at=record.recorded_at,
                updated_at=now,
                extra_json=json.dumps(record.extra, ensure_ascii=False, default=str) if record.extra else None,
            )
            self.session.add(obj)
        else:
            # 身份不可变，只做「事实补全」：非空覆盖空、状态与名称跟随最新快照
            if record.name and record.name != obj.name:
                obj.name = record.name
            if record.status and record.status != "unknown":
                obj.status = record.status
            if record.valid_from != "unknown":
                obj.valid_from = record.valid_from
            if record.valid_to != "unknown":
                obj.valid_to = record.valid_to
            if record.provider and obj.provider in ("", "unknown"):
                obj.provider = record.provider
            if record.provider_code and not obj.provider_code:
                obj.provider_code = record.provider_code
            obj.fetched_at = record.fetched_at
            obj.updated_at = now
        return obj.instrument_id

    def bulk_upsert(self, records: Iterable[InstrumentRecord], batch_size: int = 500) -> int:
        count = 0
        for record in records:
            self.upsert(record)
            count += 1
            if count % batch_size == 0:
                self.session.flush()
        self.session.flush()
        return count

    # ---------------------------------------------------------------- aliases
    def add_alias(self, record: InstrumentAliasRecord) -> bool:
        exists = self.session.scalar(
            select(InstrumentAlias.alias_id).where(
                InstrumentAlias.instrument_id == record.instrument_id,
                InstrumentAlias.alias == record.alias,
                InstrumentAlias.alias_type == record.alias_type,
            )
        )
        if exists:
            return False
        self.session.add(
            InstrumentAlias(
                instrument_id=record.instrument_id,
                alias=record.alias,
                alias_type=record.alias_type,
                source=record.source,
                valid_from=record.valid_from,
                valid_to=record.valid_to,
                fetched_at=record.fetched_at,
                recorded_at=now_utc_iso(),
            )
        )
        return True

    # ---------------------------------------------------------------- history
    def add_history_event(self, record: HistoryEventRecord) -> bool:
        """幂等写入：同一标的 + 事件类型 + 生效日 + 新值只保留一条。"""
        exists = self.session.scalar(
            select(InstrumentHistory.history_id).where(
                InstrumentHistory.instrument_id == record.instrument_id,
                InstrumentHistory.event_type == record.event_type,
                InstrumentHistory.effective_date == record.effective_date,
                InstrumentHistory.new_value.is_(record.new_value)
                if record.new_value is None
                else InstrumentHistory.new_value == record.new_value,
            )
        )
        if exists:
            return False
        self.session.add(
            InstrumentHistory(
                instrument_id=record.instrument_id,
                event_type=record.event_type,
                effective_date=record.effective_date,
                old_value=record.old_value,
                new_value=record.new_value,
                detail=record.detail,
                source=record.source,
                fetched_at=record.fetched_at,
                recorded_at=now_utc_iso(),
            )
        )
        return True

    # ---------------------------------------------------------------- mapping
    def add_mapping(self, record: ProviderMappingRecord) -> bool:
        exists = self.session.scalar(
            select(InstrumentProviderMapping.mapping_id).where(
                InstrumentProviderMapping.provider == record.provider,
                InstrumentProviderMapping.provider_code == record.provider_code,
                InstrumentProviderMapping.instrument_id == record.instrument_id,
            )
        )
        if exists:
            return False
        self.session.add(
            InstrumentProviderMapping(
                instrument_id=record.instrument_id,
                provider=record.provider,
                provider_code=record.provider_code,
                is_primary=record.is_primary,
                valid_from=record.valid_from,
                valid_to=record.valid_to,
                source=record.source,
                fetched_at=record.fetched_at,
                recorded_at=now_utc_iso(),
            )
        )
        return True

    def resolve(self, provider: str, provider_code: str) -> str | None:
        """供应商代码 -> ``instrument_id``；先查映射表，再退回主表。"""
        mapped = self.session.scalar(
            select(InstrumentProviderMapping.instrument_id).where(
                InstrumentProviderMapping.provider == provider,
                InstrumentProviderMapping.provider_code == provider_code,
            )
        )
        if mapped:
            return mapped
        return self.session.scalar(
            select(InstrumentMaster.instrument_id).where(
                InstrumentMaster.provider == provider,
                InstrumentMaster.provider_code == provider_code,
            )
        )

    # ---------------------------------------------------------------- helpers
    def count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(InstrumentMaster)) or 0)

    def count_by_type(self) -> dict[str, int]:
        rows = self.session.execute(
            select(InstrumentMaster.instrument_type, func.count()).group_by(InstrumentMaster.instrument_type)
        ).all()
        return {str(k): int(v) for k, v in rows}

    def name_dictionary(self, min_length: int = 3) -> dict[str, list[dict[str, Any]]]:
        """构建「名称 -> 标的」词典，用于新闻实体链接。

        只收录长度 >= ``min_length`` 的名称，避免「中国」「银行」这类泛词误命中。
        """
        dictionary: dict[str, list[dict[str, Any]]] = {}
        rows = self.session.execute(
            select(
                InstrumentMaster.name,
                InstrumentMaster.instrument_id,
                InstrumentMaster.instrument_type,
                InstrumentMaster.symbol,
            ).where(InstrumentMaster.name != "")
        ).all()
        for name, instrument_id, itype, symbol in rows:
            clean = str(name).strip()
            if len(clean) < min_length:
                continue
            dictionary.setdefault(clean, []).append(
                {
                    "instrument_id": instrument_id,
                    "instrument_type": itype,
                    "symbol": symbol,
                    "name": clean,
                }
            )
        return dictionary


class NewsRepository:
    """新闻入库 + 三把锁去重。"""

    def __init__(self, session: Session):
        self.session = session

    def exists(self, news_id: str) -> bool:
        return self.session.get(NewsArticle, news_id) is not None

    def insert(self, candidate: NewsCandidate) -> NewsInsertStatus:
        if self.exists(candidate.news_id):
            return NewsInsertStatus.DUPLICATE_ID

        if candidate.source_url:
            dup_url = self.session.scalar(
                select(NewsArticle.news_id).where(NewsArticle.source_url == candidate.source_url).limit(1)
            )
            if dup_url:
                return NewsInsertStatus.DUPLICATE_URL

        existing = self.session.scalar(
            select(NewsArticle).where(NewsArticle.content_hash == candidate.content_hash).limit(1)
        )
        group_id = candidate.duplicate_group_id
        status = NewsInsertStatus.INSERTED
        if existing is not None:
            if not existing.duplicate_group_id:
                existing.duplicate_group_id = existing.news_id
            group_id = existing.duplicate_group_id
            status = NewsInsertStatus.DUPLICATE_HASH

        self.session.add(
            NewsArticle(
                news_id=candidate.news_id,
                title=candidate.title,
                source=candidate.source,
                source_url=candidate.source_url,
                published_at=candidate.published_at,
                event_time=candidate.event_time,
                fetched_at=candidate.fetched_at,
                content_hash=candidate.content_hash,
                duplicate_group_id=group_id,
                related_stock=",".join(candidate.related_stock) or None,
                related_sector=",".join(candidate.related_sector) or None,
                related_theme=",".join(candidate.related_theme) or None,
                event_type=candidate.event_type,
                impact_direction=candidate.impact_direction,
                impact_duration=candidate.impact_duration,
                evidence_level=candidate.evidence_level,
                summary=candidate.summary,
                confidence=candidate.confidence,
                raw_path=candidate.raw_path,
                ingested_at=now_utc_iso(),
            )
        )
        self.session.flush()
        return status

    def count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(NewsArticle)) or 0)


class IngestionRunRepository:
    """采集审计留痕。"""

    def __init__(self, session: Session):
        self.session = session

    def start(self, source: str, endpoint: str = "", notes: dict[str, Any] | None = None) -> str:
        run_id = uuid.uuid4().hex[:16]
        self.session.add(
            IngestionRun(
                run_id=run_id,
                source=source,
                endpoint=endpoint,
                started_at=now_utc_iso(),
                notes_json=json.dumps(notes, ensure_ascii=False, default=str) if notes else None,
            )
        )
        self.session.flush()
        return run_id

    def finish(self, run_id: str, **fields: Any) -> None:
        run = self.session.get(IngestionRun, run_id)
        if run is None:
            return
        allowed = {
            "finished_at",
            "duration_ms",
            "request_count",
            "success_count",
            "failure_count",
            "rows_written",
            "http_status",
            "rate_limited",
            "circuit_state",
            "error_type",
            "error_message",
        }
        for key, value in fields.items():
            if key in allowed:
                setattr(run, key, value)
        if not run.finished_at or run.finished_at == "unknown":
            run.finished_at = now_utc_iso()
        self.session.flush()

    def requests_today(self, source: str) -> int:
        prefix = now_utc_iso()[:10]
        total = self.session.scalar(
            select(func.coalesce(func.sum(IngestionRun.request_count), 0)).where(
                IngestionRun.source == source,
                IngestionRun.started_at.like(f"{prefix}%"),
            )
        )
        return int(total or 0)

    def recent(self, source: str | None = None, limit: int = 10) -> list[IngestionRun]:
        stmt = select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(limit)
        if source:
            stmt = stmt.where(IngestionRun.source == source)
        return list(self.session.scalars(stmt).all())
