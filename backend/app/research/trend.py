"""板块趋势（Layer 3：``data/research/board_trend``）。

价格口径（P2 已拍板）：

* 申万一级：官方 ``sw_daily`` 收盘价（禁止用成分股重合成，避免幸存者偏差）；
* 中证一级：官方 ``index_daily``（10 个行业实测全部可取），若某板块无官方日线则
  回落到「按自由流通市值加权合成」，并在 ``price_source`` 标注 ``synthetic_float_mv``。

所有收益/均线/回撤都以官方收盘价（未复权指数点位，指数不受分红影响）计算；
超额收益基准是 ``000300.SH`` 与 ``000985.CSI``，两者分别计算、不取平均。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import prune_after, read_dataset, upsert_year_partition
from .boards import BENCHMARKS, Board, load_boards
from .common import clamp_end, default_end_iso, latest_published_date

logger = get_logger(__name__)

DATASET = "board_trend"
MA_WINDOWS = (5, 10, 20, 60, 120)
RET_WINDOWS = (5, 10, 20, 60)


def _board_price_series(board: Board) -> pd.DataFrame:
    """取单个板块的官方日线；缺失时返回空表由上层决定是否合成。"""
    if board.caliber == "sw":
        df = read_dataset("sw_daily", "normalized", date_col="trade_date")
        sub = df[df["ts_code"] == board.index_code]
    else:
        df = read_dataset("index_daily", "normalized", date_col="trade_date")
        sub = df[df["ts_code"] == board.index_code]
    if sub.empty:
        return pd.DataFrame(columns=["trade_date", "close", "amount"])
    out = sub[["trade_date", "close", "amount"]].copy()
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out["amount"] = pd.to_numeric(out["amount"], errors="coerce")
    return out.dropna(subset=["close"]).sort_values("trade_date").reset_index(drop=True)


def _benchmark_series() -> dict[str, pd.DataFrame]:
    df = read_dataset("index_daily", "normalized", date_col="trade_date")
    out: dict[str, pd.DataFrame] = {}
    for code in BENCHMARKS:
        sub = df[df["ts_code"] == code][["trade_date", "close"]].copy()
        if sub.empty:
            continue
        sub["close"] = pd.to_numeric(sub["close"], errors="coerce")
        out[code] = sub.dropna().sort_values("trade_date").set_index("trade_date")
    return out


def synthetic_float_mv_series(board: Board, members: pd.DataFrame) -> pd.DataFrame:
    """无官方日线时的兜底：按上一交易日自由流通市值加权合成板块收益。

    ``members`` 需含 ts_code；权重用 ``stock_daily_basic.circ_mv``，避免用当日权重
    造成的同期偏差（权重滞后一日）。
    """
    from ..db.lake import read_dataset as _read

    if members.empty:
        return pd.DataFrame(columns=["trade_date", "close", "amount"])
    codes = set(members["ts_code"].astype(str))
    px = _read("stock_daily_bwd", "normalized", date_col="trade_date")
    px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close_bwd"]].copy()
    basic = _read("stock_daily_basic", "normalized", date_col="trade_date")
    basic = basic[basic["ts_code"].isin(codes)][["ts_code", "trade_date", "circ_mv"]].copy()
    if px.empty or basic.empty:
        return pd.DataFrame(columns=["trade_date", "close", "amount"])
    px = px.sort_values(["ts_code", "trade_date"])
    px["ret"] = px.groupby("ts_code")["close_bwd"].pct_change()
    basic["circ_mv"] = pd.to_numeric(basic["circ_mv"], errors="coerce")
    merged = px.merge(basic, on=["ts_code", "trade_date"], how="left")
    merged["w"] = merged.groupby("ts_code")["circ_mv"].shift(1)
    merged = merged.dropna(subset=["ret", "w"])
    merged = merged[merged["w"] > 0]
    if merged.empty:
        return pd.DataFrame(columns=["trade_date", "close", "amount"])
    merged["wr"] = merged["ret"] * merged["w"]
    grouped = merged.groupby("trade_date").agg(wr=("wr", "sum"), w=("w", "sum"))
    grouped["ret"] = grouped["wr"] / grouped["w"]
    grouped = grouped.reset_index()
    grouped["close"] = (1.0 + grouped["ret"].fillna(0)).cumprod() * 1000.0
    grouped["amount"] = np.nan
    return grouped[["trade_date", "close", "amount"]]


def compute_board_trend(start: str = "2020-01-02", end: str | None = None) -> dict[str, Any]:
    # 统一锚点：禁止指数端比个股端多算一天（P2 交接遗留问题）
    end = clamp_end(end)
    boards = load_boards()
    benches = _benchmark_series()
    if not benches:
        return {"status": "no_benchmark"}

    frames: list[pd.DataFrame] = []
    fallback: list[str] = []
    for board in boards:
        series = _board_price_series(board)
        price_source = "official"
        if series.empty:
            from .members import csi_members_asof, csi_weight_frames

            members = csi_members_asof(csi_weight_frames(), end or default_end_iso()) if board.is_csi else pd.DataFrame()
            series = synthetic_float_mv_series(board, members)
            price_source = "synthetic_float_mv"
            fallback.append(board.board_id)
        if series.empty:
            continue

        df = series.copy()
        for window in MA_WINDOWS:
            df[f"ma{window}"] = df["close"].rolling(window).mean()
        for window in RET_WINDOWS:
            df[f"ret{window}"] = df["close"].pct_change(window)
        df["drawdown60"] = df["close"] / df["close"].rolling(60).max() - 1.0
        df["amount_pct20"] = df["amount"].rolling(20).apply(
            lambda s: float(pd.Series(s).rank(pct=True).iloc[-1]) if len(s) == 20 else np.nan, raw=False
        )

        # 超额：分别对两个基准，不取平均
        for code in BENCHMARKS:
            bench = benches.get(code)
            if bench is None:
                continue
            tag = code.split(".")[0]
            b = bench["close"].reindex(df["trade_date"]).ffill()
            for window in (20, 60):
                bench_ret = b / b.shift(window) - 1.0
                df[f"excess_{tag}_{window}"] = df[f"ret{window}"] - bench_ret.values

        df["ma_align"] = np.select(
            [
                (df["close"] > df["ma5"]) & (df["ma5"] > df["ma20"]) & (df["ma20"] > df["ma60"]),
                (df["close"] < df["ma5"]) & (df["ma5"] < df["ma20"]) & (df["ma20"] < df["ma60"]),
            ],
            ["bull", "bear"],
            default="mixed",
        )
        df["board_id"] = board.board_id
        df["caliber"] = board.caliber
        df["name"] = board.name
        df["price_source"] = price_source
        df["instrument_id"] = f"board:{board.board_id}"
        df["source"] = "sw_daily" if board.caliber == "sw" else "index_daily"
        df = df[(df["trade_date"] >= start)]
        if end:
            df = df[df["trade_date"] <= end]
        df["year"] = df["trade_date"].str[:4].astype(int)
        df["fetched_at"] = now_utc_iso()
        frames.append(df)

    if not frames:
        return {"status": "no_data"}

    result = pd.concat(frames, ignore_index=True)
    cols = [
        "trade_date", "board_id", "caliber", "name", "close",
        *(f"ma{w}" for w in MA_WINDOWS), "ma_align",
        *(f"ret{w}" for w in RET_WINDOWS),
        "excess_000300_20", "excess_000300_60", "excess_000985_20", "excess_000985_60",
        "drawdown60", "amount", "amount_pct20", "price_source", "instrument_id", "source",
        "year", "fetched_at",
    ]
    result = result[[c for c in cols if c in result.columns]]
    for year, chunk in result.groupby("year"):
        upsert_year_partition(chunk, "research", DATASET, pk=("trade_date", "board_id"), source="p2.trend")
    # 上限收敛后清掉旧分区里越界的行（否则 11-25 这类脏行会一直留着）
    pruned = prune_after(DATASET, "research", "trade_date", end)

    first_day = result["trade_date"].min()  # start 可能不是交易日（如节假日）
    first = result[result["trade_date"] == first_day]
    core = ["ma5", "ma20", "ma60", "ret20", "excess_000300_20", "excess_000985_20", "drawdown60"]
    completeness = float(first[core].notna().all(axis=1).mean()) if not first.empty else 0.0
    return {
        "status": "ok",
        "rows": int(len(result)),
        "boards": int(result["board_id"].nunique()),
        "first_date": str(first_day),
        "last_date": str(result["trade_date"].max()),
        "first_day_rows": int(len(first)),
        "first_day_complete_ratio": round(completeness, 4),
        "synthetic_boards": fallback,
        "pruned_rows": pruned,
        "board_count_by_caliber": result.groupby("caliber")["board_id"].nunique().to_dict(),
    }
