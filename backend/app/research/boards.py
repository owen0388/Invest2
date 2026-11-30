"""P2 板块体系：申万一级（官方日线）与中证一级（精确历史成分）两条线。

铁律（P2 指令第 4 节已拍板）：

* **申万线**：31 个 SW2021 一级行业，收益直接取官方 ``sw_daily``；成员只能靠每日快照
  与 ``in_date`` 近似（``sw_upper_bound``）。
* **中证线**：10 个中证一级行业，收益取官方 ``index_daily``，成员来自
  ``csi_industry_weight`` 的逐期权重（``csi_exact``）。
* 两条线 **禁止混算、禁止取平均**：``board_id`` 前缀与 ``caliber`` 字段双重隔离。

board_id 约定：``sw:801780.SI`` / ``csi:000932.SH``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import delete, select

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, read_dimension
from ..db.models import BoardMaster
from ..db.sqlite import session_scope

logger = get_logger(__name__)

SW_CALIBER = "sw"
CSI_CALIBER = "csi"
SW_MEMBER_CALIBER = "sw_snapshot"
CSI_MEMBER_CALIBER = "csi_exact"

# 基准指数（超额收益的唯一口径）
BENCHMARKS: dict[str, str] = {
    "000300.SH": "沪深300",
    "000985.CSI": "中证全指",
}


@dataclass
class Board:
    board_id: str
    caliber: str
    name: str
    level: str
    index_code: str
    price_source: str
    member_caliber: str
    member_count: int = 0
    source: str = ""

    @property
    def is_csi(self) -> bool:
        return self.caliber == CSI_CALIBER


def build_board_registry() -> list[Board]:
    """从已落盘的分类/权重数据生成板块清单（不硬编码名单）。"""
    boards: list[Board] = []

    # ---- 申万：SW2021 L1（31）+ L2（约 134，P4 新增的全市场细分参照）----
    classify = read_dimension("sw_classify")
    if not classify.empty:
        sw = classify[
            (classify["level"].astype(str).isin(["L1", "L2"])) & (classify["src"].astype(str) == "SW2021")
        ]
        available = _sw_daily_codes()
        for _, row in sw.iterrows():
            code = str(row["index_code"])
            if available and code not in available:
                continue  # 官方日线缺失的代码不建板块，避免制造空板块
            boards.append(
                Board(
                    board_id=f"sw:{code}",
                    caliber=SW_CALIBER,
                    name=str(row["industry_name"]),
                    level=str(row["level"]),
                    index_code=code,
                    price_source="official",
                    member_caliber=SW_MEMBER_CALIBER,
                    source="tushare.index_classify.SW2021",
                )
            )

    # ---- 中证：来自已落盘的权重数据（只认真正有数据的代码）----
    # level 由代码是否属于 P3 细分行业清单决定，禁止把 L2 混标成 L1。
    weights = read_dataset("csi_industry_weight", "normalized", date_col="trade_date")
    if not weights.empty:
        from ..sync.datasets import CSI_SUB_INDUSTRY

        name_map = _csi_code_to_name()
        for code, group in weights.groupby("index_code"):
            code = str(code)
            is_sub = code in CSI_SUB_INDUSTRY
            boards.append(
                Board(
                    board_id=f"csi:{code}",
                    caliber=CSI_CALIBER,
                    name=CSI_SUB_INDUSTRY[code][0] if is_sub else name_map.get(code, code),
                    level="L2" if is_sub else "L1",
                    index_code=code,
                    price_source="official",
                    member_caliber=CSI_MEMBER_CALIBER,
                    member_count=int(group["con_code"].nunique()),
                    source="tushare.index_weight",
                )
            )

    return boards


def _sw_daily_codes() -> set[str]:
    """已落盘的申万日线代码集合（据此决定哪些分类能建板块）。"""
    from sqlalchemy import text

    try:
        with session_scope() as session:
            rows = session.execute(
                text("SELECT key FROM sync_state WHERE dataset='sw_daily' AND status='ok' AND rows > 0")
            ).scalars().all()
        return {str(r) for r in rows}
    except Exception:  # noqa: BLE001 - 表可能尚未建立
        return set()


def _csi_code_to_name() -> dict[str, str]:
    """中证行业代码 -> 行业名（取自已拍板的候选表，命中的第一个代码即实际使用代码）。"""
    from ..sync.datasets import CSI_INDUSTRY_CANDIDATES, CSI_SUB_INDUSTRY

    mapping: dict[str, str] = {}
    for name, codes in CSI_INDUSTRY_CANDIDATES.items():
        for code in codes:
            mapping.setdefault(code, name)
    for code, (display, _parent) in CSI_SUB_INDUSTRY.items():
        mapping[code] = display
    return mapping


def persist_registry(boards: Iterable[Board], db_path=None) -> int:
    rows = list(boards)
    with session_scope(db_path) as session:
        session.execute(delete(BoardMaster))
        session.bulk_insert_mappings(
            BoardMaster,
            [
                {
                    "board_id": b.board_id,
                    "caliber": b.caliber,
                    "name": b.name,
                    "level": b.level,
                    "index_code": b.index_code,
                    "price_source": b.price_source,
                    "member_caliber": b.member_caliber,
                    "member_count": b.member_count,
                    "source": b.source,
                    "updated_at": now_utc_iso(),
                }
                for b in rows
            ],
        )
    return len(rows)


def load_boards(caliber: str | None = None, db_path=None) -> list[Board]:
    with session_scope(db_path) as session:
        stmt = select(BoardMaster)
        if caliber:
            stmt = stmt.where(BoardMaster.caliber == caliber)
        rows = session.scalars(stmt.order_by(BoardMaster.board_id)).all()
    return [
        Board(
            board_id=r.board_id,
            caliber=r.caliber,
            name=r.name,
            level=r.level,
            index_code=r.index_code,
            price_source=r.price_source,
            member_caliber=r.member_caliber,
            member_count=int(r.member_count or 0),
            source=r.source,
        )
        for r in rows
    ]


def board_ids_by_caliber(caliber: str, db_path=None) -> list[str]:
    return [b.board_id for b in load_boards(caliber, db_path)]
