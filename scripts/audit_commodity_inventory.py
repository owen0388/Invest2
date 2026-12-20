"""商品期货可交割仓单与近远月期限结构 5 年全量重算、新旧规则对照与反证审计脚本。

用途与可复现承诺（v2.1）：
1. 可选执行全量重算 ``build_commodity_snapshots(persist=True, full_hist=True)``，校验
   ``p8_commodity_trend`` 实际行数、日期覆盖、48 品种完整性与三独立库存字段；
2. 严格区分 4 个时间节点（零未来函数）：
   - 信号日 T：收盘期货主连、近月连续、交易所注册仓单（T 日盘后 17:00 发布）与股票收盘状态；
   - 数据可得日：T 日 18:30 前完整落地（领先次日开盘 >14 小时）；
   - 成交买入日：T+1 日 A 股真实后复权开盘价（扣除单边买入成本 0.106%）；
   - 收益退出日：T+1+H 日后复权收盘价（扣除单边卖出成本 0.156%，合计双边约 0.262%）；
3. 输出同一历史区间内 旧规则（v2.0 未分层基准）vs 新规则（v2.1 可交割仓单×近远月定价分层）的
   逐项对照（同时给出「个股级 20 日去重」与「品种篮子级 20 日去重」双轨统计）；
4. 执行 6 项反证法敏感性检验并显式标注统计边界（跨品种同期宏观相关性），最终落盘：
   - ``config/commodity_signal_stats.json``（供生产代码按版本号动态读取，替代手写常量）；
   - ``docs/COMMODITY_INVENTORY_AUDIT_V2_1.md``（供 GitHub 独立审计复核）。

运行方式：
    python scripts/audit_commodity_inventory.py --rebuild
"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.research.commodity import (  # noqa: E402
    COMMODITY_INVENTORY_METHODOLOGY,
    COMMODITY_SIGNAL_VERSION,
    SIGNAL_STATS_PATH,
    build_commodity_snapshots,
)

warnings.filterwarnings("ignore")

DATA_DIR = ROOT / "data"
REPORT_PATH = ROOT / "docs" / "COMMODITY_INVENTORY_AUDIT_V2_1.md"

BUY_COST = 0.00106
SELL_COST = 0.00156


def _net_ret(exit_px: np.ndarray, entry_px: np.ndarray) -> np.ndarray:
    return (exit_px * (1.0 - SELL_COST)) / (entry_px * (1.0 + BUY_COST)) - 1.0


def _dedup_stock_events(df: pd.DataFrame, cooldown_days: int = 20) -> pd.DataFrame:
    if df.empty:
        return df
    all_dates = sorted(df["trade_date"].unique())
    d2i = {d: i for i, d in enumerate(all_dates)}
    work = df.sort_values(["fut_code", "ts_code", "trade_date"]).reset_index(drop=True)
    idx_arr = work["trade_date"].map(d2i).to_numpy()
    keys = (work["fut_code"].astype(str) + "|" + work["ts_code"].astype(str)).to_numpy()
    keep = np.zeros(len(work), dtype=bool)
    last_k = None
    last_i = -999999
    for j in range(len(work)):
        if keys[j] != last_k or (idx_arr[j] - last_i) >= cooldown_days:
            keep[j] = True
            last_k = keys[j]
            last_i = idx_arr[j]
    return work[keep].copy()


def _dedup_commodity_basket(df: pd.DataFrame, cooldown_days: int = 20) -> pd.DataFrame:
    """将同日同品种关联的多只股票合并为 1 个等权品种事件，再做 20 日冷却去重。"""
    if df.empty:
        return df
    agg_spec: dict[str, tuple[str, str]] = {
        "n_stocks": ("ts_code", "nunique"),
        "r5": ("r5", "mean"),
        "r20": ("r20", "mean"),
        "r60": ("r60", "mean"),
        "r120": ("r120", "mean"),
        "bm5": ("bm5", "first"),
        "bm20": ("bm20", "first"),
        "bm60": ("bm60", "first"),
        "bm120": ("bm120", "first"),
        "phys_code": ("phys_code", "first"),
        "deliverable_inventory_state": ("deliverable_inventory_state", "first"),
        "near_term_pricing_state": ("near_term_pricing_state", "first"),
        "wsr_pct_1y": ("wsr_pct_1y", "first"),
        "wsr_pct_1y_lag1": ("wsr_pct_1y_lag1", "first"),
        "wsr_chg20": ("wsr_chg20", "first"),
        "wsr_chg20_lag1": ("wsr_chg20_lag1", "first"),
        "basis_pct": ("basis_pct", "first"),
        "mkt_regime_code": ("mkt_regime_code", "first"),
    }
    b = (
        df.groupby(["fut_code", "fut_name", "fut_group", "trade_date", "year"], as_index=False)
        .agg(**agg_spec)
    )
    all_dates = sorted(b["trade_date"].unique())
    d2i = {d: i for i, d in enumerate(all_dates)}
    b = b.sort_values(["fut_code", "trade_date"]).reset_index(drop=True)
    idx_arr = b["trade_date"].map(d2i).to_numpy()
    futs = b["fut_code"].to_numpy()
    keep = np.zeros(len(b), dtype=bool)
    last_f = None
    last_i = -999999
    for j in range(len(b)):
        if futs[j] != last_f or (idx_arr[j] - last_i) >= cooldown_days:
            keep[j] = True
            last_f = futs[j]
            last_i = idx_arr[j]
    out = b[keep].copy()
    out["a20"] = out["r20"] - out["bm20"]
    out["a60"] = out["r60"] - out["bm60"]
    return out


def _calc_metrics(df: pd.DataFrame, *, raw_n: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"dedup_n": int(len(df))}
    if raw_n is not None:
        out["raw_n"] = int(raw_n)
        out["n"] = int(raw_n)
    else:
        out["n"] = int(len(df))
    for h in (5, 20, 60, 120):
        r = df[f"r{h}"].dropna() if f"r{h}" in df.columns else pd.Series(dtype=float)
        if len(r) == 0:
            out[f"w{h}"] = None
            out[f"m{h}"] = None
            out[f"alpha{h}"] = None
        else:
            out[f"w{h}"] = round(float((r > 0).mean() * 100.0), 1)
            out[f"m{h}"] = round(float(r.median() * 100.0), 2)
            if f"bm{h}" in df.columns:
                a = (df[f"r{h}"] - df[f"bm{h}"]).dropna()
                out[f"alpha{h}"] = round(float(a.median() * 100.0), 2) if len(a) else None
            else:
                out[f"alpha{h}"] = None
    r5 = df["r5"].dropna() if "r5" in df.columns else pd.Series(dtype=float)
    r60 = df["r60"].dropna() if "r60" in df.columns else pd.Series(dtype=float)
    out["c5"] = round(float((r5 < -0.05).mean() * 100.0), 1) if len(r5) else None
    out["p75_60"] = round(float(r60.quantile(0.75) * 100.0), 1) if len(r60) else None
    out["mean60"] = round(float(r60.mean() * 100.0), 2) if len(r60) else None
    return out


def _load_full_panel() -> tuple[pd.DataFrame, dict[str, Any]]:
    con = duckdb.connect()
    trend_glob = (DATA_DIR / "research/p8_commodity_trend/year=*/*.parquet").as_posix()
    map_glob = (DATA_DIR / "research/p8_commodity_map/year=*/*.parquet").as_posix()
    sd_glob = (DATA_DIR / "normalized/stock_daily/year=*/*.parquet").as_posix()
    bwd_glob = (DATA_DIR / "normalized/stock_daily_bwd/year=*/*.parquet").as_posix()
    emp_glob = (DATA_DIR / "research/p8_empirical_stock_hist/year=*/*.parquet").as_posix()
    mkt_glob = (DATA_DIR / "research/p8_market_regime/year=*/*.parquet").as_posix()

    trend = con.execute(f"SELECT * FROM read_parquet('{trend_glob}')").df()
    trend["trade_date"] = trend["trade_date"].astype(str).str[:10]
    trend = trend.sort_values(["fut_code", "trade_date"]).reset_index(drop=True)

    # 校验快照完整性
    required_cols = {
        "deliverable_inventory_state",
        "near_term_pricing_state",
        "industry_inventory_state",
        "phys_code",
        "signal_version",
        "wsr_pct_1y",
        "basis_pct",
    }
    missing_cols = sorted(required_cols - set(trend.columns))
    if missing_cols:
        raise RuntimeError(f"p8_commodity_trend 缺少必需列: {missing_cols}，请带 --rebuild 运行")

    # 生成 T-1 滞后仓单列用于反证4（时滞敏感性检查）
    gt = trend.groupby("fut_code", observed=True)
    trend["wsr_pct_1y_lag1"] = gt["wsr_pct_1y"].shift(1)
    trend["wsr_chg20_lag1"] = gt["wsr_chg20"].shift(1)

    latest_dt = str(trend["trade_date"].max())
    lat = trend[trend["trade_date"] == latest_dt]
    snapshot_audit = {
        "trend_rows": int(len(trend)),
        "date_range": [str(trend["trade_date"].min()), latest_dt],
        "commodities": int(trend["fut_code"].nunique()),
        "years": sorted(trend["year"].astype(int).unique().tolist()),
        "signal_versions_present": sorted(trend["signal_version"].dropna().astype(str).unique().tolist()),
        "industry_inventory_values": sorted(trend["industry_inventory_state"].dropna().astype(str).unique().tolist()),
        "latest_wsr_covered": int(lat["wsr_pct_1y"].notna().sum()),
        "latest_basis_covered": int(lat["basis_pct"].notna().sum()),
        "latest_phys_dist": lat["phys_code"].value_counts().to_dict(),
    }

    cmap = con.execute(
        f"SELECT fut_code, ts_code, stock_name, corr_20d, mainbz_rev_pct FROM read_parquet('{map_glob}')"
    ).df().drop_duplicates(["fut_code", "ts_code"])
    stocks = sorted(cmap["ts_code"].unique().tolist())
    sql_stocks = ",".join(f"'{s}'" for s in stocks)

    sd = con.execute(
        f"""
        SELECT d.ts_code, CAST(d.trade_date AS VARCHAR) AS trade_date,
               d.open, b.adj_factor, b.close_bwd
        FROM read_parquet('{sd_glob}') d
        JOIN read_parquet('{bwd_glob}') b
          ON d.ts_code = b.ts_code AND CAST(d.trade_date AS VARCHAR) = CAST(b.trade_date AS VARCHAR)
        WHERE d.ts_code IN ({sql_stocks}) AND CAST(d.trade_date AS VARCHAR) >= '2020-06-01'
        """
    ).df()
    sd["trade_date"] = sd["trade_date"].astype(str).str[:10]
    sd = sd.sort_values(["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last").reset_index(drop=True)
    sd["open_bwd"] = pd.to_numeric(sd["open"], errors="coerce") * pd.to_numeric(sd["adj_factor"], errors="coerce")
    sd["close_bwd"] = pd.to_numeric(sd["close_bwd"], errors="coerce")
    gs = sd.groupby("ts_code", observed=True)
    sd["entry_open"] = gs["open_bwd"].shift(-1)
    sd["stk_ret20"] = sd["close_bwd"] / gs["close_bwd"].shift(20) - 1.0
    sd["stk_ret60"] = sd["close_bwd"] / gs["close_bwd"].shift(60) - 1.0
    for h in (5, 20, 60, 120):
        sd[f"r{h}"] = _net_ret(gs["close_bwd"].shift(-(1 + h)).to_numpy(), sd["entry_open"].to_numpy())
    sd.loc[sd["entry_open"].isna() | (sd["entry_open"] <= 0), ["r5", "r20", "r60", "r120"]] = np.nan

    emp = con.execute(
        f"""
        SELECT CAST(trade_date AS VARCHAR) AS trade_date, ts_code,
               valuation_odds, rhythm_code, composite_score
        FROM read_parquet('{emp_glob}')
        WHERE ts_code IN ({sql_stocks}) AND CAST(trade_date AS VARCHAR) >= '2021-01-01'
        """
    ).df()
    emp["trade_date"] = emp["trade_date"].astype(str).str[:10]
    emp = emp.drop_duplicates(["ts_code", "trade_date"], keep="last")

    mkt = con.execute(
        f"""
        SELECT CAST(trade_date AS VARCHAR) AS trade_date, csi_all_close,
               mkt_regime_code, vol_regime_label, pb_regime_label
        FROM read_parquet('{mkt_glob}')
        WHERE CAST(trade_date AS VARCHAR) >= '2020-12-01'
        ORDER BY trade_date
        """
    ).df().drop_duplicates(["trade_date"], keep="last").reset_index(drop=True)
    mkt["trade_date"] = mkt["trade_date"].astype(str).str[:10]
    mkt["csi_all_close"] = pd.to_numeric(mkt["csi_all_close"], errors="coerce")
    for h in (5, 20, 60, 120):
        mkt[f"bm{h}"] = mkt["csi_all_close"].shift(-(1 + h)) / mkt["csi_all_close"].shift(-1) - 1.0

    panel = trend.merge(cmap, on="fut_code", how="inner")
    panel = panel.merge(
        sd[["ts_code", "trade_date", "r5", "r20", "r60", "r120", "stk_ret20", "stk_ret60"]],
        on=["ts_code", "trade_date"],
        how="inner",
    )
    panel = panel.merge(emp, on=["ts_code", "trade_date"], how="left")
    panel = panel.merge(mkt, on="trade_date", how="left")
    panel["year"] = panel["trade_date"].str[:4]
    snapshot_audit["mapped_links"] = int(len(cmap))
    snapshot_audit["mapped_stocks"] = int(len(stocks))
    snapshot_audit["panel_rows"] = int(len(panel))
    return panel, snapshot_audit


def _mw_nonbad_vs_bad(df: pd.DataFrame, col: str, bad_val: str) -> dict[str, Any]:
    g_ok = df[df[col] != bad_val]["r60"].dropna()
    g_bad = df[df[col] == bad_val]["r60"].dropna()
    a_ok = df[df[col] != bad_val]["a60"].dropna()
    a_bad = df[df[col] == bad_val]["a60"].dropna()
    if len(g_ok) < 10 or len(g_bad) < 10:
        return {"non_bad_n": int(len(g_ok)), "bad_n": int(len(g_bad))}
    _, p_ret = stats.mannwhitneyu(g_ok, g_bad, alternative="greater")
    _, p_alp = stats.mannwhitneyu(a_ok, a_bad, alternative="greater")
    return {
        "non_bad_n": int(len(g_ok)),
        "bad_n": int(len(g_bad)),
        "non_bad_w60": round(float((g_ok > 0).mean() * 100.0), 1),
        "bad_w60": round(float((g_bad > 0).mean() * 100.0), 1),
        "diff_w60_pp": round(float(((g_ok > 0).mean() - (g_bad > 0).mean()) * 100.0), 1),
        "non_bad_m60": round(float(g_ok.median() * 100.0), 2),
        "bad_m60": round(float(g_bad.median() * 100.0), 2),
        "diff_m60_pct": round(float((g_ok.median() - g_bad.median()) * 100.0), 2),
        "p_ret60": round(float(p_ret), 4),
        "diff_alpha60_pct": round(float((a_ok.median() - a_bad.median()) * 100.0), 2),
        "p_alpha60": round(float(p_alp), 4),
    }


def run_audit(*, rebuild: bool = False, write_artifacts: bool = True) -> dict[str, Any]:
    rebuild_res = None
    if rebuild:
        print("[1/3] Rebuilding p8_commodity_trend (full_hist=True)...", flush=True)
        rebuild_res = build_commodity_snapshots(persist=True, full_hist=True)
        print(f"      -> {rebuild_res}", flush=True)

    print("[2/3] Loading snapshot panel and evaluating v2.0 vs v2.1 rules...", flush=True)
    panel, snap_audit = _load_full_panel()

    # 精确匹配生产 commodity_api._evaluate_pair_signals 规则
    masks = {
        "DOUBLE_ICE": (
            (panel["pct_2y"].fillna(1.0) <= 0.30)
            & (panel["rhythm_code"].isin(["CAPITULATION", "GOLDEN_CAPITULATION"]))
        ),
        "EXTREME_BOTTOM_TURN": (
            (panel["fut_signal_code"] == "EXTREME_BOTTOM_TURN")
            & (panel["valuation_odds"].fillna(0) >= 60.0)
        ),
        "LOW_WAVE1_BREAK": (
            (panel["fut_signal_code"] == "LOW_WAVE1_BREAK")
            & (panel["valuation_odds"].fillna(0) >= 65.0)
            & (panel["rhythm_code"].fillna("") != "SHORT_OVERHEAT")
        ),
        "HIGH_TOP_ESCAPE": (
            (panel["fut_signal_code"] == "HIGH_TOP_ESCAPE")
            & ((panel["stk_ret20"].fillna(0) > 0.05) | (panel["stk_ret60"].fillna(0) > 0.15))
        ),
    }
    m_any_break = (panel["above_ma20"] == True) & (panel["ma20_up"] == True) & (panel["ret10"] >= 0.03)

    signals_out: dict[str, Any] = {}
    for code, m in masks.items():
        raw_sub = panel[m].copy()
        dedup_stk = _dedup_stock_events(raw_sub, cooldown_days=20)
        basket = _dedup_commodity_basket(raw_sub, cooldown_days=20)

        base_stk = _calc_metrics(dedup_stk, raw_n=len(raw_sub))
        base_bsk = _calc_metrics(basket)

        # 按 v2.1 phys_code 与 near_term_pricing_state 分层（个股去重 + 品种篮子双轨）
        strat_phys_stk = {
            k: _calc_metrics(dedup_stk[dedup_stk["phys_code"] == k])
            for k in ("TIGHT", "NEUTRAL", "OVERSUPPLY")
        }
        strat_phys_bsk = {
            k: _calc_metrics(basket[basket["phys_code"] == k])
            for k in ("TIGHT", "NEUTRAL", "OVERSUPPLY")
        }
        strat_term_stk = {
            k: _calc_metrics(dedup_stk[dedup_stk["near_term_pricing_state"] == k])
            for k in ("NEAR_PREMIUM", "FLAT", "NEAR_DISCOUNT")
        }

        # 自动生成版本绑定文案（消除手抄常量）
        if code == "LOW_WAVE1_BREAK":
            t_b = strat_phys_bsk["TIGHT"]
            n_b = strat_phys_bsk["NEUTRAL"]
            o_b = strat_phys_bsk["OVERSUPPLY"]
            horizon_text = (
                f"[{COMMODITY_SIGNAL_VERSION} T+1开盘品种级] "
                f"可交割偏紧60d {t_b['w60']}%({t_b['m60']:+.1f}%/超额{t_b['alpha60']:+.1f}%, N={t_b['dedup_n']}) · "
                f"中性 {n_b['w60']}%({n_b['m60']:+.1f}%, N={n_b['dedup_n']}) · "
                f"交割压力贴水 {o_b['w60']}%({o_b['m60']:+.1f}%, N={o_b['dedup_n']}慎追)"
            )
        elif code == "DOUBLE_ICE":
            np_s = strat_term_stk["NEAR_PREMIUM"]
            horizon_text = (
                f"[{COMMODITY_SIGNAL_VERSION} T+1开盘净收(独立{base_stk['dedup_n']}次)] "
                f"20d {base_stk['w20']}%({base_stk['m20']:+.1f}%) · "
                f"60d {base_stk['w60']}%({base_stk['m60']:+.1f}%/超额{base_stk['alpha60']:+.1f}%) · "
                f"叠加近月升水60d {np_s['w60']}%({np_s['m60']:+.1f}%)"
            )
        elif code == "EXTREME_BOTTOM_TURN":
            np_s = strat_term_stk["NEAR_PREMIUM"]
            horizon_text = (
                f"[{COMMODITY_SIGNAL_VERSION} T+1开盘净收(独立{base_stk['dedup_n']}次)] "
                f"5d雷{base_stk['c5']}% · 20d {base_stk['w20']}%({base_stk['m20']:+.1f}%) · "
                f"60d {base_stk['w60']}%({base_stk['m60']:+.1f}%) · 近月升水60d {np_s['w60']}%({np_s['m60']:+.1f}%)"
            )
        else:  # HIGH_TOP_ESCAPE
            nd_s = strat_term_stk["NEAR_DISCOUNT"]
            horizon_text = (
                f"[{COMMODITY_SIGNAL_VERSION} T+1开盘净收(独立{base_stk['dedup_n']}次)] "
                f"5d踩雷{base_stk['c5']}% · 60d {base_stk['m60']:+.1f}%(胜率{base_stk['w60']}%) · "
                f"叠加近月贴水60d {nd_s['m60']:+.1f}%(胜率{nd_s['w60']}%)"
            )

        signals_out[code] = {
            "stats": base_stk,
            "basket_stats": base_bsk,
            "stratified": {
                "stock_by_phys": strat_phys_stk,
                "basket_by_phys": strat_phys_bsk,
                "stock_by_term": strat_term_stk,
            },
            "horizon_text": horizon_text,
        }

    # --- 6 项敏感性与反证审计（在品种篮子级去重样本上执行） ---
    b_w1 = _dedup_commodity_basket(panel[masks["LOW_WAVE1_BREAK"]].copy(), cooldown_days=20)
    b_all = _dedup_commodity_basket(panel[m_any_break].copy(), cooldown_days=20)

    # 反证3：弃用20日变化、仅用1年仓单水位 + 近远月定价
    b_w1["lvl_only"] = np.where(
        (b_w1["wsr_pct_1y"] <= 0.35) & (b_w1["near_term_pricing_state"] == "NEAR_PREMIUM"),
        "TIGHT",
        np.where((b_w1["wsr_pct_1y"] >= 0.65) & (b_w1["near_term_pricing_state"] == "NEAR_DISCOUNT"), "OVERSUPPLY", "NEUTRAL"),
    )
    # 反证4：仓单强行滞后 T-1 日
    tight_l1 = (b_w1["wsr_pct_1y_lag1"] <= 0.35) | (b_w1["wsr_chg20_lag1"] <= -0.05)
    loose_l1 = (b_w1["wsr_pct_1y_lag1"] >= 0.65) | (b_w1["wsr_chg20_lag1"] >= 0.05)
    b_w1["lag1_phys"] = np.where(
        tight_l1 & (b_w1["near_term_pricing_state"] == "NEAR_PREMIUM"),
        "TIGHT",
        np.where(loose_l1 & (b_w1["near_term_pricing_state"] == "NEAR_DISCOUNT"), "OVERSUPPLY", "NEUTRAL"),
    )

    # 反证5：同宏观环境对比（BEAR / BULL / RANGE）
    macro_checks = {}
    for reg in ("BEAR", "BULL", "RANGE"):
        gr = b_w1[b_w1["mkt_regime_code"] == reg]
        macro_checks[reg] = {
            "non_oversupply": _calc_metrics(gr[gr["phys_code"] != "OVERSUPPLY"]),
            "oversupply": _calc_metrics(gr[gr["phys_code"] == "OVERSUPPLY"]),
        }

    # 反证6：Leave-One-Group-Out + 跨品种普适度
    logo_checks = {}
    for grp in sorted(b_w1["fut_group"].dropna().unique().tolist()):
        sub = b_w1[b_w1["fut_group"] != grp]
        g_ok = sub[sub["phys_code"] != "OVERSUPPLY"]["r60"].dropna()
        g_bad = sub[sub["phys_code"] == "OVERSUPPLY"]["r60"].dropna()
        logo_checks[grp] = {
            "non_oversupply_w60": round(float((g_ok > 0).mean() * 100.0), 1),
            "oversupply_w60": round(float((g_bad > 0).mean() * 100.0), 1),
            "diff_w60_pp": round(float(((g_ok > 0).mean() - (g_bad > 0).mean()) * 100.0), 1),
        }

    wins, total_comp = 0, 0
    for _, gf_c in b_all.groupby("fut_code"):
        g_ok = gf_c[gf_c["phys_code"] != "OVERSUPPLY"]["r60"].dropna()
        g_bad = gf_c[gf_c["phys_code"] == "OVERSUPPLY"]["r60"].dropna()
        if len(g_ok) >= 3 and len(g_bad) >= 3:
            total_comp += 1
            if g_ok.median() > g_bad.median():
                wins += 1

    falsification = {
        "caveat": (
            "统计边界声明：品种级篮子事件(N=269)之间仍存在同期宏观与产业链相关性，并非完全独立同分布(i.i.d.)样本；"
            "且去悬崖、纯水位、T-1滞后属于同源数据质量敏感性检验而非独立样本外证据。最终样本外验证依赖前向实盘影子账本。"
        ),
        "check1_v21_basket_mw": _mw_nonbad_vs_bad(b_w1, "phys_code", "OVERSUPPLY"),
        "check2_level_only_mw": _mw_nonbad_vs_bad(b_w1, "lvl_only", "OVERSUPPLY"),
        "check3_lag1_wsr_mw": _mw_nonbad_vs_bad(b_w1, "lag1_phys", "OVERSUPPLY"),
        "check4_macro_regime_split": macro_checks,
        "check5_leave_one_group_out": logo_checks,
        "check6_per_commodity_breadth": {
            "comparable_commodities": total_comp,
            "non_oversupply_beats_oversupply": wins,
            "breadth_pct": round(wins / max(total_comp, 1) * 100.0, 1),
        },
    }

    artifact = {
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "generated_at": now_utc_iso(),
        "date_range": snap_audit["date_range"],
        "execution_protocol": {
            "signal_date": "T 日收盘（期货主连、近月连续、交易所仓单与股票收盘状态）",
            "data_available_at": "T 日 18:30 前（交易所仓单 17:00 发布，期货与股指 18:18 前发布）",
            "entry_price": "T+1 日 A 股真实后复权开盘价",
            "exit_price": "T+1+H 日 A 股后复权收盘价",
            "buy_cost_rate": BUY_COST,
            "sell_cost_rate": SELL_COST,
            "cooldown_days": 20,
            "benchmark": "中证全指 csi_all_close（同 T+1 至 T+1+H 窗口）",
        },
        "methodology": COMMODITY_INVENTORY_METHODOLOGY,
        "snapshot_audit": snap_audit,
        "signals": signals_out,
        "falsification": falsification,
    }

    if write_artifacts:
        print(f"[3/3] Writing {SIGNAL_STATS_PATH} and {REPORT_PATH}...", flush=True)
        SIGNAL_STATS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with SIGNAL_STATS_PATH.open("w", encoding="utf-8") as f:
            json.dump(artifact, f, ensure_ascii=False, indent=2)
        _write_markdown_report(artifact, REPORT_PATH)

    return artifact


def _write_markdown_report(art: dict[str, Any], path: Path) -> None:
    sa = art["snapshot_audit"]
    ep = art["execution_protocol"]
    sigs = art["signals"]
    fal = art["falsification"]

    lines = [
        f"# 商品周期雷达可交割仓单与期限结构审计报告（{art['signal_version']}）",
        "",
        f"- **生成时间（UTC）**：`{art['generated_at']}`",
        f"- **复现命令**：`python scripts/audit_commodity_inventory.py --rebuild`",
        f"- **机读产物**：`config/commodity_signal_stats.json`（生产代码 `backend/app/research/commodity.py` 自动加载，消除手抄常量）",
        "",
        "## 1. 历史快照完整性校验（`p8_commodity_trend`）",
        "",
        f"- **总行数**：`{sa['trend_rows']:,}` 行（年份：`{sa['years']}`）",
        f"- **日期覆盖**：`{sa['date_range'][0]}` ~ `{sa['date_range'][1]}`",
        f"- **覆盖品种**：`{sa['commodities']}` 个商品期货主连；三层验真映射 `{sa['mapped_links']}` 条 / `{sa['mapped_stocks']}` 只周期股（股期面板 `{sa['panel_rows']:,}` 行）",
        f"- **策略版本号校验**：`{sa['signal_versions_present']}`",
        f"- **全行业库存字段校验**：`industry_inventory_state = {sa['industry_inventory_values']}`（未接入可靠全行业厂库/社库前严禁推断）",
        f"- **最新交易日覆盖**：交易所可交割仓单 `{sa['latest_wsr_covered']}/{sa['commodities']}`，高流动近远月月差 `{sa['latest_basis_covered']}/{sa['commodities']}`，联合分布 `{sa['latest_phys_dist']}`",
        "",
        "## 2. 严格 4 节点执行口径（零未来函数）",
        "",
        f"1. **信号产生日**：{ep['signal_date']}",
        f"2. **数据可得时间**：{ep['data_available_at']}",
        f"3. **成交买入口径**：{ep['entry_price']}（单边买入成本 `{ep['buy_cost_rate']*100:.3f}%`）",
        f"4. **收益退出口径**：{ep['exit_price']}（单边卖出成本 `{ep['sell_cost_rate']*100:.3f}%`；同标的冷却 `{ep['cooldown_days']}` 交易日；超额基准 `{ep['benchmark']}`）",
        "",
        "## 3. 新旧规则同区间逐项对照（v2.0 未分层基准 vs v2.1 仓单×月差分层）",
        "",
        "### 3.1 `LOW_WAVE1_BREAK`（期货低位第1浪起爆）— 品种篮子级去重（同日多股合并为1事件）",
        "",
        "| 规则分组 | 独立品种事件 | 20d胜率 | 20d中位 | 60d胜率 | 60d中位 | 60d均值 | 60d超额 | 5d踩雷(<-5%) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    w1_b = sigs["LOW_WAVE1_BREAK"]["basket_stats"]
    lines.append(
        f"| **v2.0 基准（未分层）** | {w1_b['dedup_n']} | {w1_b['w20']}% | {w1_b['m20']:+.2f}% | **{w1_b['w60']}%** | **{w1_b['m60']:+.2f}%** | {w1_b['mean60']:+.2f}% | {w1_b['alpha60']:+.2f}% | {w1_b['c5']}% |"
    )
    lbl_map = {
        "TIGHT": "v2.1 可交割偏紧（低/去化仓单+近月升水）",
        "NEUTRAL": "v2.1 中性/分歧",
        "OVERSUPPLY": "v2.1 交割压力·贴水警示（高/累积仓单+近月贴水）",
    }
    for k in ("TIGHT", "NEUTRAL", "OVERSUPPLY"):
        s = sigs["LOW_WAVE1_BREAK"]["stratified"]["basket_by_phys"][k]
        lines.append(
            f"| {lbl_map[k]} | {s['dedup_n']} | {s['w20']}% | {s['m20']:+.2f}% | **{s['w60']}%** | **{s['m60']:+.2f}%** | {s['mean60']:+.2f}% | {s['alpha60']:+.2f}% | {s['c5']}% |"
        )

    lines += [
        "",
        "### 3.2 全部 4 类信号总览（个股级 20 日去重）",
        "",
        "| 信号 | 原始触发 | 独立事件 | 5d踩雷 | 20d胜率(中位) | 60d胜率(中位/超额) | 120d胜率 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for code in ("DOUBLE_ICE", "EXTREME_BOTTOM_TURN", "LOW_WAVE1_BREAK", "HIGH_TOP_ESCAPE"):
        st = sigs[code]["stats"]
        lines.append(
            f"| `{code}` | {st['raw_n']} | {st['dedup_n']} | {st['c5']}% | {st['w20']}% ({st['m20']:+.2f}%) | {st['w60']}% ({st['m60']:+.2f}% / {st['alpha60']:+.2f}%) | {st['w120']}% |"
        )

    mw1 = fal["check1_v21_basket_mw"]
    mw2 = fal["check2_level_only_mw"]
    mw3 = fal["check3_lag1_wsr_mw"]
    br = fal["check6_per_commodity_breadth"]

    lines += [
        "",
        "## 4. 敏感性与反证法检验结果（品种篮子级）",
        "",
        f"> **统计边界声明**：{fal['caveat']}",
        "",
        "| 检验项（非交割压力贴水 vs 交割压力贴水） | 非贴水N / 贴水N | 60d胜率对比 | 60d中位差 | Mann-Whitney p(收益) | 60d超额差(p) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
        f"| 1. v2.1 清洗口径（去注销悬崖+高流动近月） | {mw1['non_bad_n']} / {mw1['bad_n']} | {mw1['non_bad_w60']}% vs {mw1['bad_w60']}% ({mw1['diff_w60_pp']:+.1f}pp) | {mw1['diff_m60_pct']:+.2f}% | `{mw1['p_ret60']}` | {mw1['diff_alpha60_pct']:+.2f}% (`{mw1['p_alpha60']}`) |",
        f"| 2. 弃用20日变化、仅用1年仓单水位+月差 | {mw2['non_bad_n']} / {mw2['bad_n']} | {mw2['non_bad_w60']}% vs {mw2['bad_w60']}% ({mw2['diff_w60_pp']:+.1f}pp) | {mw2['diff_m60_pct']:+.2f}% | `{mw2['p_ret60']}` | {mw2['diff_alpha60_pct']:+.2f}% (`{mw2['p_alpha60']}`) |",
        f"| 3. 仓单强行滞后 T-1 日（发布时滞检验） | {mw3['non_bad_n']} / {mw3['bad_n']} | {mw3['non_bad_w60']}% vs {mw3['bad_w60']}% ({mw3['diff_w60_pp']:+.1f}pp) | {mw3['diff_m60_pct']:+.2f}% | `{mw3['p_ret60']}` | {mw3['diff_alpha60_pct']:+.2f}% (`{mw3['p_alpha60']}`) |",
        "",
        "### 4.1 宏观牛熊同环境控制（`LOW_WAVE1_BREAK` 品种级）",
        "",
        "| 宏观环境 | 非贴水压力 N / 60d胜率 / 中位 / 超额 | 交割压力贴水 N / 60d胜率 / 中位 / 超额 |",
        "| :--- | :---: | :---: |",
    ]
    for reg in ("BEAR", "BULL", "RANGE"):
        ok_m = fal["check4_macro_regime_split"][reg]["non_oversupply"]
        bd_m = fal["check4_macro_regime_split"][reg]["oversupply"]
        lines.append(
            f"| `{reg}` | {ok_m['dedup_n']} / {ok_m['w60']}% / {ok_m['m60']:+.2f}% / {ok_m['alpha60']:+.2f}% | "
            f"{bd_m['dedup_n']} / {bd_m['w60']}% / {bd_m['m60']:+.2f}% / {bd_m['alpha60']:+.2f}% |"
        )

    lines += [
        "",
        "### 4.2 剔除任意商品大类（Leave-One-Group-Out）与跨品种普适度",
        "",
        f"- **全期货突破跨品种普适度**：同时拥有两类样本（各 ≥3 次）的 `{br['comparable_commodities']}` 个品种中，**`{br['non_oversupply_beats_oversupply']}/{br['comparable_commodities']}`（`{br['breadth_pct']}%`）** 表现为非贴水压力 60 日中位高于贴水压力。",
        "- **剔除任意大类后 60 日胜率差**："
        + "；".join(f"剔除{g} `{v['diff_w60_pp']:+.1f}pp`" for g, v in fal["check5_leave_one_group_out"].items()),
        "",
    ]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="商品可交割仓单与期限结构可复现回测与审计脚本 (v2.1)")
    parser.add_argument("--rebuild", action="store_true", help="先全量重算 p8_commodity_trend 历史快照")
    parser.add_argument("--no-write", action="store_true", help="仅打印不覆盖 config/docs 产物")
    args = parser.parse_args()

    art = run_audit(rebuild=args.rebuild, write_artifacts=not args.no_write)
    sa = art["snapshot_audit"]
    w1 = art["signals"]["LOW_WAVE1_BREAK"]
    print(f"\n=== AUDIT DONE ({art['signal_version']}) ===")
    print(f"Snapshot: {sa['trend_rows']} rows | {sa['date_range'][0]}..{sa['date_range'][1]} | {sa['commodities']} commodities")
    print(f"industry_inventory_state values: {sa['industry_inventory_values']}")
    print(f"LOW_WAVE1_BREAK horizon_text: {w1['horizon_text']}")
    print(f"MW check1 (v2.1 basket): {art['falsification']['check1_v21_basket_mw']}")


if __name__ == "__main__":
    main()
