"""复权口径：物理固化后复权 ``close_bwd``，前复权 ``close_fwd`` 走 DuckDB 动态视图。

为什么这样切（P2 指令第 4 节已拍板）：

* **后复权** ``close_bwd = close * adj_factor``：历史值只与「当天及以前的除权」有关，
  Tushare 的 ``adj_factor`` 是累计因子，历史行不会因新分红而改写 → 可以物理固化，
  所有收益率、均线、回撤一律用它。
* **前复权** ``close_fwd = close_bwd / 最新 adj_factor``：基准日一变，整条历史都会变，
  物理写死就必然被反复覆写、破坏增量幂等 → 用视图按最新因子实时算，只用于展示。
* 两者在**最新交易日必然相等**（因为分母就是当天的因子），这是自洽性校验的抓手。
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset, upsert_year_partition
from .adj_utils import attach_adj_factor

logger = get_logger(__name__)

BWD_DATASET = "stock_daily_bwd"
VIEW_DB = "research.duckdb"


def materialize_close_bwd(db_path=None, start: str = "2019-06-01", end: str | None = None) -> dict[str, Any]:
    """按年把 ``close * adj_factor`` 固化到 Layer 2 的 ``stock_daily_bwd``。

    幂等：主键 (trade_date, ts_code) + 年分区覆盖写；重跑结果完全一致。

    ``end`` 默认取「当年 + 1 年 12-31」而不是写死 2026-12-31——写死会让跨年后
    的调用静默只算到上年末。
    """
    daily = read_dataset("stock_daily", "normalized", start=start, end=end, date_col="trade_date")
    if daily.empty:
        return {"status": "no_data"}
    adj = read_dataset("stock_adj_factor", "normalized", start=start, end=end, date_col="trade_date")
    if adj.empty:
        return {"status": "no_adj_factor"}

    # 先左连接、再按标的 ffill：直接 fillna(1.0) 会把累计因子（如 3.2）在断档日
    # 打回 1.0，凭空造出一段 -69% 的假暴跌。
    merged = attach_adj_factor(
        daily[["ts_code", "trade_date", "close"]],
        adj[["ts_code", "trade_date", "adj_factor"]],
    )
    # 只有「整段都没有因子、被兜底成 1.0」的行才算真缺失（断档由 ffill 补齐）
    missing_adj = int(merged.get("_adj_fallback", pd.Series(False, index=merged.index)).sum())
    merged["close"] = pd.to_numeric(merged["close"], errors="coerce")
    merged = merged.dropna(subset=["close"])
    merged["close_bwd"] = merged["close"] * merged["adj_factor"]
    merged["instrument_id"] = daily.set_index(["ts_code", "trade_date"]).loc[
        list(zip(merged["ts_code"], merged["trade_date"])), "instrument_id"
    ].values
    merged["year"] = merged["trade_date"].str[:4].astype(int)
    merged["source"] = "tushare.daily*adj_factor"
    merged["fetched_at"] = now_utc_iso()

    total = 0
    for _, chunk in merged.groupby("year"):
        upsert_year_partition(
            chunk[["ts_code", "trade_date", "close", "adj_factor", "close_bwd", "instrument_id", "year", "source", "fetched_at"]],
            "normalized",
            BWD_DATASET,
            pk=("trade_date", "ts_code"),
            source="tushare.daily*adj_factor",
        )
        total += len(chunk)

    return {
        "status": "ok",
        "rows": total,
        "stocks": int(merged["ts_code"].nunique()),
        "first_date": str(merged["trade_date"].min()),
        "last_date": str(merged["trade_date"].max()),
        "missing_adj_rows": missing_adj,
        "missing_adj_ratio": round(missing_adj / total, 6) if total else 0.0,
        "rule": "close_bwd = close * adj_factor；adj_factor 缺失（如部分北交所标的）按 1.0 处理，"
                "该部分等价于未复权，已计入 missing_adj_rows",
    }


def ensure_views() -> dict[str, Any]:
    """在 ``data/research/research.duckdb`` 中创建复权视图（可被任意 SQL 客户端查询）。"""
    try:
        import duckdb
    except Exception as exc:  # noqa: BLE001
        return {"status": "no_duckdb", "error": str(exc)}

    base = layer_dir("normalized") / BWD_DATASET
    glob = (base / "**" / "*.parquet").as_posix()
    target = layer_dir("research") / VIEW_DB
    con = duckdb.connect(str(target))
    try:
        con.execute(
            f"""
            CREATE OR REPLACE VIEW v_close_bwd AS
            SELECT ts_code, trade_date, close, adj_factor, close_bwd, instrument_id
            FROM read_parquet('{glob}')
            """
        )
        con.execute(
            """
            CREATE OR REPLACE VIEW v_close_fwd AS
            WITH latest AS (
                SELECT ts_code, MAX(trade_date) AS last_date FROM v_close_bwd GROUP BY ts_code
            ),
            factor AS (
                SELECT b.ts_code, b.adj_factor AS latest_adj
                FROM v_close_bwd b JOIN latest l
                  ON b.ts_code = l.ts_code AND b.trade_date = l.last_date
            )
            SELECT b.ts_code,
                   b.trade_date,
                   b.close,
                   b.adj_factor,
                   f.latest_adj,
                   b.close_bwd / f.latest_adj AS close_fwd,
                   'close_fwd = close_bwd / 最新交易日 adj_factor（基准日随最新交易日滚动）' AS caliber_note
            FROM v_close_bwd b JOIN factor f USING (ts_code)
            """
        )
        stats = con.execute(
            "SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM v_close_bwd"
        ).fetchone()
    finally:
        con.close()

    manifest = {
        "status": "ok",
        "view_db": str(target),
        "rows": int(stats[0]),
        "first_date": str(stats[1]),
        "last_date": str(stats[2]),
        "views": ["v_close_bwd", "v_close_fwd"],
        "generated_at": now_utc_iso(),
    }
    (layer_dir("research") / "views_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def forward_adjusted(ts_code: str, as_of: str | None = None) -> pd.DataFrame:
    """读取某只股票的前复权序列（展示用，不落盘）。"""
    import duckdb

    target = layer_dir("research") / VIEW_DB
    if not target.exists():
        ensure_views()
    con = duckdb.connect(str(target), read_only=True)
    try:
        sql = "SELECT * FROM v_close_fwd WHERE ts_code = ?"
        params: list[Any] = [ts_code]
        if as_of:
            sql += " AND trade_date <= ?"
            params.append(as_of)
        return con.execute(sql + " ORDER BY trade_date", params).df()
    finally:
        con.close()
