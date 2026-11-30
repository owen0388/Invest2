"""P7 载体质量画像（Layer 3：``data/research/vehicle_quality`` + ``stock_quality``）。

前端直供的 as-of 结构，不做任何选择或推荐，只描述「这个载体好不好下手」。

ETF 侧
------
* 纯度：沿用 P4 规则（前十大持仓 ≥60% 属该板块 且 ≥40% 净值），
  直接复用 `etf_board_map.overlap`，不再重算持仓；
* 流动性：20 日均成交额；
* 折溢价：``close / nav - 1`` 的 20 日均值；
* 跟踪误差：ETF 日收益与板块指数日收益之差的 60 日标准差。

个股侧
------
* 流动性分位：20 日均成交额在**本板块内**的分位；
* 估值分位：P6 稳健口径（`pb` 为主、`ep_ttm` 为辅），同样用板块内分位；
* 财报排雷标记：**仅限 P1 已有字段**（预亏/扣非为负/负债率/经营现金流/ST），PIT。

``fina_audit``（审计意见）与 ``pledge_stat``（质押率）不在 P1 库内，**本模块不调用**。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition

logger = get_logger(__name__)

ETF_DATASET = "vehicle_quality"
STOCK_DATASET = "stock_quality"


def _month_end_dates(calendar: list[str], start: str, end: str) -> list[str]:
    """按月取最后一个交易日，作为 as-of 快照日（日频没必要，且体积大）。"""
    s = pd.Series([d for d in calendar if start <= d <= end])
    if s.empty:
        return []
    return sorted(s.groupby(s.str[:7]).max().tolist())


def compute_etf_quality(dates: list[str]) -> pd.DataFrame:
    amap = read_dataset("etf_board_map", "findings")
    if amap.empty or not dates:
        return pd.DataFrame()
    nav = read_dataset("etf_nav", "normalized", date_col="nav_date")
    daily = read_dataset("etf_daily", "normalized", date_col="trade_date")
    if nav.empty or daily.empty:
        return pd.DataFrame()

    # etf_nav 的净值字段是 unit_nav（单位净值），不是 nav
    nav = nav.copy()
    nav["unit_nav"] = pd.to_numeric(nav["unit_nav"], errors="coerce")
    nav = nav.dropna(subset=["unit_nav"])[["ts_code", "nav_date", "unit_nav"]]
    nav = nav.rename(columns={"unit_nav": "nav"}).sort_values(["ts_code", "nav_date"])

    daily = daily.copy()
    daily["close"] = pd.to_numeric(daily["close"], errors="coerce")
    daily["amount"] = pd.to_numeric(daily["amount"], errors="coerce")

    rows: list[dict] = []
    for rec in amap.itertuples(index=False):
        if rec.etf_code is None or (isinstance(rec.etf_code, float) and np.isnan(rec.etf_code)):
            continue
        code = str(rec.etf_code)
        d = daily[daily["ts_code"] == code].sort_values("trade_date")
        n = nav[nav["ts_code"] == code].sort_values("nav_date")
        if d.empty:
            continue
        for day in dates:
            hist = d[d["trade_date"] <= day].tail(20)
            if hist.empty:
                continue
            nav_hist = n[n["nav_date"] <= day].tail(1)
            premium = (
                float(hist["close"].iloc[-1] / nav_hist["nav"].iloc[-1] - 1.0)
                if not nav_hist.empty and nav_hist["nav"].iloc[-1] else None
            )
            rows.append({
                "trade_date": day,
                "board_id": rec.board_id,
                "etf_code": code,
                "overlap": float(rec.overlap) if pd.notna(rec.overlap) else None,
                "amount_ma20": round(float(hist["amount"].mean()), 2) if hist["amount"].notna().any() else None,
                "premium": round(premium, 6) if premium is not None else None,
                "as_of_date": str(rec.as_of_date),
            })
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    # 跟踪误差：ETF 日收益与板块指数日收益之差的 60 日标准差
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    if not trend.empty:
        close = trend.pivot_table(index="trade_date", columns="board_id", values="close").sort_index()
        etf_close = daily.pivot_table(index="trade_date", columns="ts_code", values="close").sort_index()
        errs = []
        for rec in df.itertuples(index=False):
            if rec.board_id not in close.columns or rec.etf_code not in etf_close.columns:
                errs.append(None)
                continue
            b = close[rec.board_id].pct_change()
            e = etf_close[rec.etf_code].pct_change()
            joined = pd.concat([b, e], axis=1).dropna().loc[:rec.trade_date].tail(60)
            errs.append(round(float((joined.iloc[:, 1] - joined.iloc[:, 0]).std()), 6) if len(joined) > 5 else None)
        df["tracking_error"] = errs
    df["source"] = "p7.vehicle_quality"
    df["fetched_at"] = now_utc_iso()
    return df


def compute_stock_quality(dates: list[str], snapshot: pd.DataFrame) -> pd.DataFrame:
    """个股流动性/估值/排雷画像，直接用角色快照的当日成分截面。"""
    if snapshot.empty:
        return pd.DataFrame()
    basic = read_dataset("stock_daily_basic", "normalized", date_col="trade_date")
    if basic.empty:
        return pd.DataFrame()
    basic = basic.copy()
    for c in ("pb", "pe_ttm", "circ_mv"):
        basic[c] = pd.to_numeric(basic[c], errors="coerce")
    basic["ep"] = np.where(basic["pe_ttm"] > 0, 1.0 / basic["pe_ttm"], np.nan)
    basic = basic[["trade_date", "ts_code", "pb", "ep"]]

    df = snapshot[snapshot["trade_date"].isin(set(dates))].copy()
    df = df.merge(basic, on=["trade_date", "ts_code"], how="left")
    g = df.groupby(["trade_date", "board_id"], observed=True)
    df["amt_pct"] = g["amt20"].rank(pct=True)
    df["pb_pct"] = g["pb"].rank(pct=True)
    df["ep_pct"] = g["ep"].rank(pct=True)
    def _flag(col: str) -> pd.Series:
        return df[col].fillna(False).astype(bool) if col in df.columns else pd.Series(False, index=df.index)

    df["radar_flag"] = (
        _flag("is_st") | _flag("neg_forecast")
        | (pd.to_numeric(df["profit_dedt"], errors="coerce") < 0)
        | (pd.to_numeric(df["debt_to_assets"], errors="coerce") >= 85.0)
        | (pd.to_numeric(df["n_cashflow_act"], errors="coerce") < 0)
    )
    out = df[[
        "trade_date", "board_id", "ts_code", "ret20", "dd20", "amt20", "circ_mv",
        "pb", "ep", "amt_pct", "pb_pct", "ep_pct", "radar_flag",
        "is_leader", "is_core", "is_elastic", "is_follow", "is_excluded",
    ]].copy()
    out["source"] = "p7.stock_quality"
    out["fetched_at"] = now_utc_iso()
    return out


def build_vehicle_quality(
    *, calendar: list[str], snapshot: pd.DataFrame, persist: bool = True,
    start: str = "2020-01-02", end: str = "2024-06-30",
) -> dict[str, Any]:
    dates = _month_end_dates(calendar, start, end)
    etf = compute_etf_quality(dates)
    stock = compute_stock_quality(dates, snapshot)

    if persist:
        if not etf.empty:
            e = etf.copy()
            e["year"] = e["trade_date"].str[:4].astype(int)
            for _y, chunk in e.groupby("year"):
                upsert_year_partition(
                    chunk, "research", ETF_DATASET, pk=("trade_date", "board_id"), source="p7.quality"
                )
        if not stock.empty:
            s2 = stock.copy()
            s2["year"] = s2["trade_date"].str[:4].astype(int)
            for _y, chunk in s2.groupby("year"):
                upsert_year_partition(
                    chunk, "research", STOCK_DATASET,
                    pk=("trade_date", "board_id", "ts_code"), source="p7.quality",
                )

    return {
        "status": "ok",
        "dates": len(dates),
        "etf_rows": int(len(etf)),
        "stock_rows": int(len(stock)),
        "etf_boards": int(etf["board_id"].nunique()) if not etf.empty else 0,
        "first_date": str(etf["trade_date"].min()) if not etf.empty else None,
        "last_date": str(etf["trade_date"].max()) if not etf.empty else None,
    }
