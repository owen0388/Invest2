"""影子运行账本：只增不改的每日冻结快照。

为什么要有它：W-buffer 的结论之所以还只是「候选」，是因为 2024-07 之后的样本已被看过
（BURNED_OOS）。2027 年起才会有真正干净的新数据。在那之前，每天把当日状态冻结下来，
等新样本到来时就有零成本的现场记录——不需要重跑历史，也不给「事后解释」留空间。

纪律：
* **只增不改**：同一交易日已存在记录就跳过，绝不覆盖；
* **物理隔离**：落 ``data/research/p8_shadow_log``，与 P6/P7 的 BURNED_OOS 历史分区完全分开；
* **只读上游**：本模块只读快照与选择序列，不写任何 Layer 1~5 表。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition

logger = get_logger(__name__)

SHADOW_DATASET = "p8_shadow_log"
SEGMENT = "SHADOW_LIVE"


def _existing_dates() -> set[str]:
    try:
        df = read_dataset(SHADOW_DATASET, "research", date_col="trade_date")
    except Exception:  # noqa: BLE001
        return set()
    if df.empty:
        return set()
    return {str(d) for d in df["trade_date"].unique()}


def freeze(day: str | None = None, *, persist: bool = True) -> dict[str, Any]:
    """冻结某交易日的雷达状态。已冻结则原样返回，不覆盖。"""
    from .rules import latest_period, pool_status
    from .snapshot import anchor_date, build_board_rank

    day = day or anchor_date()
    done = _existing_dates()
    if day in done:
        return {"status": "already_frozen", "trade_date": day, "appended": 0}

    board = build_board_rank(day)
    if board.empty:
        return {"status": "empty", "trade_date": day, "appended": 0}
    board = pool_status(board, day)

    lp = latest_period(day)
    held = set(lp.get("holdings") or [])

    out = board.copy()
    out["segment"] = SEGMENT
    out["oos_label"] = ""            # 冻结记录本身是上线后现场，不属于 BURNED_OOS
    out["freeze_kind"] = "shadow"
    out["frozen_at"] = now_utc_iso()
    out["in_pool"] = out["board_id"].isin(held)
    out["source"] = "p8.shadow"
    out["fetched_at"] = out["frozen_at"]
    out["year"] = pd.to_datetime(out["trade_date"]).dt.year

    keep = [
        "trade_date", "board_id", "board_name", "caliber", "level",
        "zone_status", "pool_rank", "pool_size", "weeks_in_pool", "in_pool",
        "strength_pct", "crowding_pct", "valuation_pct", "breadth_pct",
        "etf_code", "executable", "cash_slot_share",
        "segment", "oos_label", "freeze_kind", "frozen_at", "source", "fetched_at", "year",
    ]
    out = out[[c for c in keep if c in out.columns]].copy()

    if persist:
        for _y, chunk in out.groupby("year"):
            upsert_year_partition(
                chunk, "research", SHADOW_DATASET,
                pk=("trade_date", "board_id"), source="p8.shadow",
            )
        logger.info("shadow frozen: %s rows=%d", day, len(out))

    return {
        "status": "frozen",
        "trade_date": day,
        "appended": int(len(out)),
        "holdings": sorted(held),
        "entry_boards": out.loc[out["zone_status"] == "Top2 进场区", "board_id"].tolist(),
    }


def ledger(*, limit: int = 250) -> list[dict[str, Any]]:
    df = read_dataset(SHADOW_DATASET, "research", date_col="trade_date")
    if df.empty:
        return []
    df = df.sort_values(["trade_date", "pool_rank"]).tail(limit)
    obj = df.astype(object).where(pd.notna(df), None)
    return obj.to_dict("records")
