"""SQLite 元数据模型（SQLAlchemy 2.0 声明式）。

职责边界（重要）：SQLite 只存**身份、映射、血缘、采集审计**等小体量元数据；
行情/财务/成分等时序数据一律落 Parquet + DuckDB（见 ``lake.py``）。
禁止把百万行行情塞进 SQLite。

时间字段约定（承自总纲 3.3）：所有表都有 ``source`` + ``fetched_at``；
``recorded_at`` 表示本行写入系统的时刻；未知时间写 ``unknown``。
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..core.timeutil import now_utc_iso


class Base(DeclarativeBase):
    pass


def _utc_now() -> str:
    return now_utc_iso()


class InstrumentMaster(Base):
    """标的身份主表：一行一个 ``instrument_id``，永不复用、永不改写。"""

    __tablename__ = "instrument_master"

    instrument_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instrument_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")

    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    provider_code: Mapped[str] = mapped_column(String(32), nullable=False, default="")

    valid_from: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    valid_to: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")

    source: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    fetched_at: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    recorded_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utc_now)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utc_now)
    extra_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("provider", "provider_code", name="uq_master_provider_code"),
        Index("ix_master_type_status", "instrument_type", "status"),
    )


class InstrumentAlias(Base):
    """别名表：旧代码、曾用名、简称、英文名等，用于新闻/公告实体链接。"""

    __tablename__ = "instrument_aliases"

    alias_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("instrument_master.instrument_id"), nullable=False, index=True
    )
    alias: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    alias_type: Mapped[str] = mapped_column(String(24), nullable=False, default="name")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    valid_from: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    valid_to: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    recorded_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utc_now)
    fetched_at: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")

    __table_args__ = (
        UniqueConstraint("instrument_id", "alias", "alias_type", name="uq_alias_unique"),
    )


class InstrumentHistory(Base):
    """身份变更事件流：更名、代码变更、退市、重新上市、类型变更。"""

    __tablename__ = "instrument_history"

    history_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("instrument_master.instrument_id"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    effective_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    old_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    new_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    fetched_at: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    recorded_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utc_now)

    __table_args__ = (Index("ix_history_instrument_date", "instrument_id", "effective_date"),)


class InstrumentProviderMapping(Base):
    """多源映射表：同一标的不同供应商代码（含历史失效代码）。"""

    __tablename__ = "instrument_provider_mapping"

    mapping_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("instrument_master.instrument_id"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    provider_code: Mapped[str] = mapped_column(String(64), nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    valid_from: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    valid_to: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    fetched_at: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    recorded_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utc_now)

    __table_args__ = (
        UniqueConstraint("provider", "provider_code", "instrument_id", name="uq_mapping_triplet"),
        Index("ix_mapping_lookup", "provider", "provider_code"),
    )


class NewsArticle(Base):
    """新闻结构化表。P0 只做「结构化落库 + 去重 + 初步实体链接」，
    不做情绪打分、不做推荐（P3 及以后）。"""

    __tablename__ = "news_articles"

    news_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    source_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    published_at: Mapped[str] = mapped_column(String(40), nullable=False, default="unknown", index=True)
    event_time: Mapped[str] = mapped_column(String(40), nullable=False, default="unknown")
    fetched_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)

    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    duplicate_group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    related_stock: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_sector: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_theme: Mapped[str | None] = mapped_column(Text, nullable=True)

    event_type: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    impact_direction: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    impact_duration: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    evidence_level: Mapped[str] = mapped_column(String(16), nullable=False, default="media")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    raw_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ingested_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class IngestionRun(Base):
    """采集审计日志：一次采集作业一行，限流/熔断/异常都必须留痕。"""

    __tablename__ = "ingestion_runs"

    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    started_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)
    finished_at: Mapped[str] = mapped_column(String(40), nullable=False, default="unknown")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rate_limited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    circuit_state: Mapped[str] = mapped_column(String(16), nullable=False, default="closed")
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes_json: Mapped[str | None] = mapped_column(Text, nullable=True)


def utcnow_str() -> str:
    """供脚本复用的 UTC 时间戳字符串。"""
    return now_utc_iso()


# ============================================================ P1 同步与质量元数据
class SyncState(Base):
    """按「数据集 + 键（交易日/报告期/标的）」记录同步进度，支撑断点续跑与幂等。"""

    __tablename__ = "sync_state"

    dataset: Mapped[str] = mapped_column(String(48), primary_key=True)
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class QualityGateResult(Base):
    """质量门禁留痕：任一 gate 失败都会阻断该批入库。"""

    __tablename__ = "quality_gate_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    dataset: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    gate: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class DatasetManifest(Base):
    """数据集清单：落盘后登记规模，供报告与监控读取。"""

    __tablename__ = "dataset_manifest"

    dataset: Mapped[str] = mapped_column(String(48), primary_key=True)
    layer: Mapped[str] = mapped_column(String(16), nullable=False, default="normalized")
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    last_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    years_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class SwMemberSnapshot(Base):
    """申万真实成分日快照——从 P1 第一个运行日起每日落盘，只增不改。"""

    __tablename__ = "sw_member_snapshot"

    as_of_date: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    l1_code: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    l1_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    l2_code: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    l2_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    l3_code: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    l3_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    in_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    out_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    is_new: Mapped[str] = mapped_column(String(4), nullable=False, default="unknown")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="tushare.index_member_all")
    fetched_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class SwMembershipRecon(Base):
    """历史成分近似还原结果（in_date 单端过滤 + 剔除退市股），带偏差标注。"""

    __tablename__ = "sw_membership_recon"

    as_of_date: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    l1_code: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    l3_code: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    method: Mapped[str] = mapped_column(String(32), nullable=False, default="in_date_delist_filter")
    note: Mapped[str] = mapped_column(String(255), nullable=False, default="upper_bound")

    __table_args__ = (Index("ix_sw_recon_l1", "as_of_date", "l1_code"),)


class StInterval(Base):
    """ST/*ST 状态区间（由 namechange 重建）。"""

    __tablename__ = "st_intervals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    is_st: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    start_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    end_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    ann_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="tushare.namechange")
    fetched_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class DelistInfo(Base):
    """退市信息：stock_basic 无 delist_date 时，以 daily 最后交易日近似。"""

    __tablename__ = "delist_info"

    ts_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    list_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    delist_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    method: Mapped[str] = mapped_column(String(48), nullable=False, default="last_daily_trade_date")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="tushare.daily")
    fetched_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


# ============================================================ P2 研究层元数据
class BoardMaster(Base):
    """板块主表：申万一级（官方日线）与中证一级（精确历史成分）两条线，禁止混算。"""

    __tablename__ = "board_master"

    board_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    caliber: Mapped[str] = mapped_column(String(16), nullable=False)  # sw / csi
    name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    level: Mapped[str] = mapped_column(String(8), nullable=False, default="L1")
    index_code: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    price_source: Mapped[str] = mapped_column(String(24), nullable=False, default="official")
    member_caliber: Mapped[str] = mapped_column(String(24), nullable=False, default="sw_snapshot")
    member_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)


class BoardMemberVersion(Base):
    """板块成员版本表：由快照/权重差分生成的 enter / exit 事件，构成自有真值时间线。"""

    __tablename__ = "board_member_version"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    board_id: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    caliber: Mapped[str] = mapped_column(String(24), nullable=False)  # csi_exact / sw_snapshot
    ts_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    event: Mapped[str] = mapped_column(String(8), nullable=False)  # enter / exit
    effective_date: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    snapshot_date: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(40), nullable=False, default=_utc_now)

    __table_args__ = (
        Index("ix_bmv_board_date", "board_id", "effective_date"),
        Index("ix_bmv_unique", "board_id", "ts_code", "event", "effective_date", unique=True),
    )
