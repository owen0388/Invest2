"""可复现审计脚本：v2.2 三重防泡沫锁 + 状态机优先级修复 + 等月加权反聚集验证。

严格执行：
1. 信号来自已落盘的 PIT 历史表 `p8_empirical_stock_hist`（含 pb_pit / pb_cs_pit / pb_pct_pit / runup2y_pit / dv_pit / elg5_pit / roe_pit）；
2. 买入执行价 = T+1 真实开盘价（剔除次日一字涨停无法买入 >= +9.5%）；
3. 显式买卖单边成本（股票买入 0.106% + 卖出 0.156%）；
4. 同股同策略 20 交易日冷却去重，同时汇报原始与去重样本数；
5. 反聚集验证：除合并样本胜率外，强制汇报「等月加权胜率（每月等权）」与「2026 熊市样本外胜率」，杜绝 2024-02 / 2022-05 V 型大底月虚高幻觉；
6. 输出机器可读 `config/strategy_audit_v2_2.json`，供 `backend/app/p8/strategies.py` 版本绑定读取。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT_JSON = ROOT / "config" / "strategy_audit_v2_2.json"

BUY_COST = 0.00106
SELL_COST = 0.00156
STRATEGY_VERSION = "v2.2_anti_bubble"


def _net_ret(entry_px: pd.Series, exit_px: pd.Series) -> pd.Series:
    return (exit_px * (1.0 - SELL_COST)) / (entry_px * (1.0 + BUY_COST)) - 1.0


def _dedup_20d(sub: pd.DataFrame, d_idx: dict[str, int]) -> pd.DataFrame:
    if sub.empty:
        return sub
    sub = sub.sort_values(["ts_code", "trade_date"])
    keep: list[Any] = []
    last_i: dict[str, int] = {}
    for idx, row in sub.iterrows():
        c = str(row["ts_code"])
        i = d_idx[str(row["trade_date"])]
        if c not in last_i or (i - last_i[c]) >= 20:
            keep.append(idx)
            last_i[c] = i
    return sub.loc[keep]


def _calc_stats(sub: pd.DataFrame) -> dict[str, Any]:
    s5 = sub["net_5"].dropna()
    s20 = sub["net_20"].dropna()
    s60 = sub["net_60"].dropna()
    s120 = sub["net_120"].dropna()
    ex20 = sub["exc_20"].dropna()
    ex60 = sub["exc_60"].dropna()

    def _em_win(col: str) -> float | None:
        tmp = sub.dropna(subset=[col])
        if tmp.empty:
            return None
        ym = tmp.groupby(tmp["trade_date"].str[:7])[col].apply(lambda x: float(np.mean(x > 0)))
        return round(float(ym.mean()) * 100.0, 1) if len(ym) else None

    sub26 = sub[sub["year"] == "2026"]
    s60_26 = sub26["net_60"].dropna()
    s20_26 = sub26["net_20"].dropna()

    return {
        "n": int(len(s20)),
        "n_60": int(len(s60)),
        "win_5": round(float(np.mean(s5 > 0)) * 100.0, 1) if len(s5) else None,
        "med_5": round(float(np.median(s5)) * 100.0, 2) if len(s5) else None,
        "crash_5": round(float(np.mean(s5 < -0.08)) * 100.0, 1) if len(s5) else None,
        "win_20": round(float(np.mean(s20 > 0)) * 100.0, 1) if len(s20) else None,
        "med_20": round(float(np.median(s20)) * 100.0, 2) if len(s20) else None,
        "exc_20": round(float(np.median(ex20)) * 100.0, 2) if len(ex20) else None,
        "em_win_20": _em_win("net_20"),
        "win_60": round(float(np.mean(s60 > 0)) * 100.0, 1) if len(s60) else None,
        "med_60": round(float(np.median(s60)) * 100.0, 2) if len(s60) else None,
        "p75_60": round(float(np.percentile(s60, 75)) * 100.0, 1) if len(s60) else None,
        "exc_60": round(float(np.median(ex60)) * 100.0, 2) if len(ex60) else None,
        "em_win_60": _em_win("net_60"),
        "win_120": round(float(np.mean(s120 > 0)) * 100.0, 1) if len(s120) else None,
        "med_120": round(float(np.median(s120)) * 100.0, 2) if len(s120) else None,
        "y2026_n_20": int(len(s20_26)),
        "y2026_win_20": round(float(np.mean(s20_26 > 0)) * 100.0, 1) if len(s20_26) else None,
        "y2026_med_20": round(float(np.median(s20_26)) * 100.0, 2) if len(s20_26) else None,
        "y2026_n_60": int(len(s60_26)),
        "y2026_win_60": round(float(np.mean(s60_26 > 0)) * 100.0, 1) if len(s60_26) else None,
        "y2026_med_60": round(float(np.median(s60_26)) * 100.0, 2) if len(s60_26) else None,
    }


def _fmt_pct(v: float | None, signed: bool = False) -> str:
    if v is None:
        return "–"
    return f"{v:+.1f}%" if signed else f"{v:.1f}%"


def main() -> None:
    con = duckdb.connect()
    print("Loading rebuilt p8_empirical_stock_hist + market_regime + prices...")
    df = con.execute("""
        WITH emp AS (
            SELECT trade_date, ts_code, valuation_odds, trend_structure, composite_score,
                   quintile, risk_gate, rhythm_code,
                   dv_pit, elg5_pit, mf5_pit, pe_pit, pb_pit, pb_cs_pit, pb_pct_pit, runup2y_pit, roe_pit, debt_pit
            FROM read_parquet('data/research/p8_empirical_stock_hist/**/*.parquet', hive_partitioning=true)
        ),
        bwd AS (
            SELECT trade_date, ts_code, close_bwd
            FROM read_parquet('data/normalized/stock_daily_bwd/**/*.parquet', hive_partitioning=true)
        ),
        sd AS (
            SELECT trade_date, ts_code, open, close
            FROM read_parquet('data/normalized/stock_daily/**/*.parquet', hive_partitioning=true)
        )
        SELECT e.*, b.close_bwd, sd.open, sd.close
        FROM emp e
        LEFT JOIN bwd b USING (trade_date, ts_code)
        LEFT JOIN sd USING (trade_date, ts_code)
        ORDER BY e.ts_code, e.trade_date
    """).df()

    mr = con.execute("""
        SELECT trade_date, mkt_regime_code, amt_pct250, pb_pct750
        FROM read_parquet('data/research/p8_market_regime/**/*.parquet', hive_partitioning=true)
    """).df().drop_duplicates("trade_date")

    idx = con.execute("""
        SELECT trade_date, close AS idx_close
        FROM read_parquet('data/normalized/index_daily/**/*.parquet', hive_partitioning=true)
        WHERE ts_code = '000985.CSI'
        ORDER BY trade_date
    """).df().drop_duplicates("trade_date")

    for h in (5, 20, 60, 120):
        idx[f"idx_ret_{h}"] = idx["idx_close"].shift(-(h + 1)) / idx["idx_close"].shift(-1) - 1.0

    df = df.merge(mr, on="trade_date", how="left").merge(
        idx[["trade_date", "idx_ret_5", "idx_ret_20", "idx_ret_60", "idx_ret_120"]], on="trade_date", how="left"
    )
    df["year"] = df["trade_date"].str[:4]

    # Classify macro regime bucket identically to strategies._resolve_regime_bucket
    def _bucket(r_code: pd.Series, vol: pd.Series, pb: pd.Series) -> pd.Series:
        code = r_code.fillna("RANGE").astype(str).str.upper()
        is_blv = (code == "BEAR") & (vol <= 0.20) & (pb <= 0.35)
        return np.where(is_blv, "BEAR_LOW_VOL", np.where(code.isin(["BULL", "RANGE", "BEAR"]), code, "RANGE"))

    df["regime_bucket"] = _bucket(df["mkt_regime_code"], df["amt_pct250"], df["pb_pct750"])

    g = df.groupby("ts_code", observed=True)
    df["ma20"] = g["close_bwd"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    df["bias20"] = df["close_bwd"] / df["ma20"] - 1.0
    df["ret5"] = g["close_bwd"].transform(lambda s: s / s.shift(5) - 1.0)
    df["ret20"] = g["close_bwd"].transform(lambda s: s / s.shift(20) - 1.0)

    df["adj_ratio"] = df["close_bwd"] / df["close"].replace(0, np.nan)
    df["open_bwd"] = df["open"] * df["adj_ratio"]
    df["next_open_bwd"] = g["open_bwd"].shift(-1)
    df["next_open_gap"] = df["next_open_bwd"] / df["close_bwd"] - 1.0
    tradable = df["next_open_bwd"].notna() & (df["next_open_bwd"] > 0) & (df["next_open_gap"] < 0.095)

    for h in (5, 20, 60, 120):
        exit_px = g["close_bwd"].shift(-(h + 1))
        df[f"net_{h}"] = np.where(tradable, _net_ret(df["next_open_bwd"], exit_px), np.nan)
        df[f"exc_{h}"] = df[f"net_{h}"] - df[f"idx_ret_{h}"]

    dates = sorted(df["trade_date"].unique())
    d_idx = {d: i for i, d in enumerate(dates)}

    # --- Exact v2.2 strategy conditions ---
    anti_bubble = (
        df["pb_pit"].notna() & (df["pb_pit"] <= 5.0)
        & df["pb_cs_pit"].notna() & (df["pb_cs_pit"] <= 0.75)
        & df["pb_pct_pit"].notna() & (df["pb_pct_pit"] <= 0.40)
        & df["runup2y_pit"].notna() & (df["runup2y_pit"] < 4.5)
    )
    gc_base = (
        (df["rhythm_code"] == "GOLDEN_CAPITULATION")
        & (df["risk_gate"] != "VETO")
        & (df["ret5"].isna() | (df["ret5"] < 0.10))
        & (df["bias20"].isna() | (df["bias20"] < 0.08))
    )
    low_pb_mkt = df["pb_pct750"].notna() & (df["pb_pct750"] <= 0.35)

    c_div_elg = gc_base & anti_bubble & (df["dv_pit"] >= 2.5) & (df["elg5_pit"] > 0)
    c_lowpb_roe = gc_base & anti_bubble & (~c_div_elg) & low_pb_mkt & (df["roe_pit"] >= 8.0)
    c_div = gc_base & anti_bubble & (~c_div_elg) & (~c_lowpb_roe) & (df["dv_pit"] >= 2.5)
    c_gc_pro = c_div_elg | c_lowpb_roe | c_div

    c_bubble_warn = (
        df["rhythm_code"].isin(["GOLDEN_CAPITULATION", "CAPITULATION"])
        & (
            (df["pb_pit"] > 6.0)
            | (df["pb_cs_pit"] > 0.85)
            | (df["runup2y_pit"] >= 5.0)
        )
    )

    c_div_dip = (
        (df["dv_pit"] >= 4.0)
        & (df["pe_pit"] >= 1.0) & (df["pe_pit"] <= 18.0)
        & (df["roe_pit"] >= 8.0)
        & (df["debt_pit"].isna() | (df["debt_pit"] < 75.0))
        & (df["pb_pct_pit"] <= 0.30)
        & (df["ret20"] <= -0.03)
        & (df["mf5_pit"].isna() | (df["mf5_pit"] > 0))
        & (df["runup2y_pit"].isna() | (df["runup2y_pit"] < 4.5))
    )

    strategies_spec = {
        "GC_PRO_DIV_ELG": c_div_elg,
        "GC_PRO_LOWPB_ROE": c_lowpb_roe,
        "GC_PRO_DIV": c_div,
        "GOLDEN_CAP_PRO": c_gc_pro,
        "BUBBLE_CRASH_WARN": c_bubble_warn,
        "DIVIDEND_DIP": c_div_dip,
    }

    results: dict[str, Any] = {}
    for code, mask in strategies_spec.items():
        raw_sub = df[mask].copy()
        dd_sub = _dedup_20d(raw_sub, d_idx)
        st = _calc_stats(dd_sub)
        st["raw_n"] = int(len(raw_sub))
        st["dedup_n"] = int(len(dd_sub))
        by_reg: dict[str, Any] = {}
        for rk in ("BULL", "RANGE", "BEAR", "BEAR_LOW_VOL"):
            rsub = dd_sub[dd_sub["regime_bucket"] == rk]
            by_reg[rk] = _calc_stats(rsub)
        st["by_regime"] = by_reg
        results[code] = st
        print(
            f"{code:18s} | raw={st['raw_n']:5d} dedup={st['dedup_n']:4d} | "
            f"5d={_fmt_pct(st['win_5'])}(雷{_fmt_pct(st['crash_5'])}) | "
            f"20d={_fmt_pct(st['win_20'])}({_fmt_pct(st['med_20'], True)},em={_fmt_pct(st['em_win_20'])}) | "
            f"60d={_fmt_pct(st['win_60'])}({_fmt_pct(st['med_60'], True)},em={_fmt_pct(st['em_win_60'])}) | "
            f"26年60d={_fmt_pct(st['y2026_win_60'])}({_fmt_pct(st['y2026_med_60'], True)})"
        )

    script_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
    payload = {
        "strategy_version": STRATEGY_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "audit_script": "scripts/audit_gc_pro_v2_2.py",
        "audit_script_sha256_16": script_hash,
        "date_range": [str(df["trade_date"].min()), str(df["trade_date"].max())],
        "cost_model": {"buy_rate": BUY_COST, "sell_rate": SELL_COST, "dedup_cooldown_days": 20, "entry_price": "T+1_open_excl_limit_up"},
        "anti_bubble_gate": {
            "pb_max": 5.0,
            "pb_cs_pct_max": 0.75,
            "pb_pct_3y_max": 0.40,
            "runup_2y_max": 4.5,
            "block_veto": True,
            "block_overheat": True,
        },
        "bubble_warn_gate": {
            "pb_gt": 6.0,
            "pb_cs_pct_gt": 0.85,
            "runup_2y_ge": 5.0,
        },
        "strategies": results,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved audited stats -> {OUT_JSON} (version={STRATEGY_VERSION}, hash={script_hash})")


if __name__ == "__main__":
    main()
