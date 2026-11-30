"""P5 单因子诊断矩阵（Layer 5：``data/findings/diagnostic_*``）。

这是「扩维因子的准入前体检」。三条纪律：

1. **只在 IS 段算**：所有输出行的时间范围都裁到 ``splits.IS``；函数返回前调用
   ``assert_screening_scope``，一旦混入 OOS 直接抛 ``OOSLeakError``。
2. **方向双向报告**：每个因子同时给 ``+1``（高档为信号）与 ``-1``（低档为信号）。
   估值类因子的方向先验与动量类天然相反，**必须先看证据再定方向**，
   禁止「用样本挑方向后只报好的那个」——所以两个方向都会落盘，且都要出现在报告里。
3. **准入沿用 P4 口径**：两子区间 pooled events ≥ 30 且 |胜率差| ≤ 10pp。

另外两项体检：

* **同源重复**：新因子与既有因子的横截面秩相关（逐日 Spearman 后取均值），
  ``|ρ| > 0.6`` 判为同源，不入模。
* **分市场状态条件统计**：用「000985 的 60 日趋势」与「csi L1 板块 ret20 离散度」
  两个代理变量切市场状态，看因子的 pooled 胜率是否只在某一状态下有效。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition
from .signal_stats import _event_mask, _stats
from .signals import HIGH_Q, LOW_Q
from .splits import IS1_END, IS1_START, IS2_START, IS_END, assert_screening_scope, clip

logger = get_logger(__name__)

FACTOR_DATASET = "diagnostic_factors"
CORR_DATASET = "diagnostic_correlation"

BENCH = "000300"
HORIZON = 20
MIN_EVENTS = 30
MAX_WIN_DIFF_PP = 10.0
CORR_THRESHOLD = 0.6

# 原有 4 因子（P4 入模）+ q_a60（P4 未过门，保留作对照）
OLD_FACTORS: dict[str, str] = {
    "q_ret20": "20 日动量分位",
    "q_ret60": "60 日动量分位",
    "q_up": "上涨占比分位",
    "q_nh20": "20 日新高占比分位",
    "q_a60": "站上 60 日线占比分位",
}

# P5 新维度因子 -> (维度, 中文名, 方向先验假设)
# prior 只写「为什么这个方向有先验」，最终方向仍由 IS 段证据决定
NEW_FACTORS: dict[str, dict[str, str]] = {
    "q_pb": {"dim": "valuation", "label": "PB 中位数分位", "prior": "低估值溢价（先验 -1）"},
    "q_ep": {"dim": "valuation", "label": "盈利收益率(ep_ttm)分位", "prior": "高 EP = 便宜（先验 +1）"},
    "q_dv": {"dim": "valuation", "label": "股息率分位", "prior": "高股息防御（先验 +1）"},
    "q_turn": {"dim": "turnover", "label": "换手率中位数分位", "prior": "高换手=过热（先验 -1）"},
    "q_amt_share": {"dim": "crowding", "label": "成交额占比分位", "prior": "拥挤度反向（先验 -1）"},
    "q_turn_disp": {"dim": "crowding", "label": "成员换手离散度分位", "prior": "分歧度（先验不明）"},
    "q_mf": {"dim": "moneyflow", "label": "主力净流入强度分位", "prior": "资金流入（先验 +1）"},
    "q_margin": {"dim": "margin", "label": "融资余额占流通市值分位", "prior": "杠杆拥挤（先验 -1）"},
    "q_hk": {"dim": "hk_hold", "label": "北向持股占比分位", "prior": "外资增持（先验 +1）"},
}

ALL_FACTORS: dict[str, str] = {**OLD_FACTORS, **{k: v["label"] for k, v in NEW_FACTORS.items()}}


# ------------------------------------------------------------------ 面板
def build_diagnostic_panel(*, clip_is: bool = True) -> tuple[pd.DataFrame, dict[str, Any]]:
    """信号面板 + 新维度因子。

    ``clip_is=True``（默认）= 筛选用面板，裁到 IS 段并断言上界；
    ``clip_is=False`` = walk-forward 用，需要 OOS 段的因子值来前推，但**筛选**
    （``_window_factor_selection``）只能取训练窗内的日期，那里会再断言一次。
    """
    from .signals import build_signal_panel

    panel, meta = build_signal_panel()
    if panel.empty:
        return panel, {"status": meta.get("status", "empty_panel")}

    dim = read_dataset("board_dimension", "research", date_col="trade_date")
    if dim.empty:
        return pd.DataFrame(), {"status": "missing_board_dimension"}

    keep = ["trade_date", "board_id"] + [c for c in NEW_FACTORS if c in dim.columns]
    merged = panel.merge(dim[keep], on=["trade_date", "board_id"], how="left", validate="one_to_one")

    if clip_is:
        merged = clip(merged, "IS")
        assert_screening_scope(merged, purpose="build_diagnostic_panel")
    return merged, {"status": "ok", "rows": int(len(merged)), "last_date": str(merged["trade_date"].max()),
                    "is_clipped": bool(clip_is)}


# ------------------------------------------------------------------ 市场状态
def _market_state(panel: pd.DataFrame) -> pd.DataFrame:
    """两个代理变量：000985 的 60 日趋势、csi L1 板块 ret20 横截面离散度。"""
    idx = read_dataset("index_daily", "normalized", date_col="trade_date")
    state = pd.DataFrame({"trade_date": sorted(panel["trade_date"].unique())})
    if not idx.empty:
        sub = idx[idx["ts_code"] == "000985.CSI"][["trade_date", "close"]].copy()
        sub["close"] = pd.to_numeric(sub["close"], errors="coerce")
        sub = sub.dropna().sort_values("trade_date")
        sub["trend60"] = sub["close"] / sub["close"].shift(60) - 1.0
        trend = sub[["trade_date", "trend60"]].copy()
        trend["trade_date"] = trend["trade_date"].astype(str)
        state = state.merge(trend, on="trade_date", how="left")
    else:
        state["trend60"] = np.nan

    l1 = panel[(panel["caliber"] == "csi_exact") & (panel["level"] == "L1")]
    if not l1.empty and "ret20" in l1.columns:
        disp = l1.groupby("trade_date", observed=True)["ret20"].std().rename("dispersion").reset_index()
        state = state.merge(disp, on="trade_date", how="left")
    else:
        state["dispersion"] = np.nan

    state["state_trend"] = np.where(state["trend60"] > 0, "trend_bull",
                                    np.where(state["trend60"].notna(), "trend_bear", "unknown"))
    med = state["dispersion"].median()
    state["state_disp"] = np.where(state["dispersion"] >= med, "disp_high",
                                    np.where(state["dispersion"].notna(), "disp_low", "unknown"))
    return state


# ------------------------------------------------------------------ 主计算
def _factor_events(panel: pd.DataFrame, factor: str, direction: int) -> pd.Series:
    """方向 +1 = 高档触发；-1 = 低档触发。事件口径取 False->True 上升沿。"""
    q = panel[factor]
    flag = (q >= HIGH_Q) if direction > 0 else (q <= LOW_Q)
    flag = flag.fillna(False).astype(bool)
    # 事件必须按板块做上升沿，否则同一波连续性会重复计入
    return (
        flag.groupby(panel["board_id"], observed=True)
        .transform(_event_mask)
        .fillna(False)
        .astype(bool)
    )


def _pooled_row(
    values: np.ndarray, mask: np.ndarray, dates: np.ndarray, *, factor: str, direction: int,
    base: dict[str, Any], state: str = "all",
) -> dict[str, Any] | None:
    sel = mask & np.isfinite(values)
    keep = mask & ~np.isnan(values)
    if keep.sum() == 0:
        return None
    stats = _stats(values[keep])
    row = dict(base)
    row.update(stats)
    row["state"] = state
    row["date_min"] = str(dates[keep].min())
    row["date_max"] = str(dates[keep].max())
    return row


def compute_diagnostics(*, persist: bool = True) -> dict[str, Any]:
    panel, meta = build_diagnostic_panel()
    if panel.empty:
        return {"status": meta.get("status", "empty_panel")}

    if f"excess_{BENCH}_{HORIZON}" not in panel.columns:
        return {"status": "missing_forward_excess"}

    state = _market_state(panel)
    panel = panel.merge(state, on="trade_date", how="left")
    panel = panel.sort_values(["board_id", "trade_date"]).reset_index(drop=True)

    values = panel[f"excess_{BENCH}_{HORIZON}"].to_numpy(dtype=float)
    dates = panel["trade_date"].to_numpy()
    seg_is1 = (dates >= IS1_START) & (dates <= IS1_END)
    seg_is2 = (dates >= IS2_START) & (dates <= IS_END)
    state_trend = panel["state_trend"].to_numpy()
    state_disp = panel["state_disp"].to_numpy()

    rows: list[dict[str, Any]] = []
    fetched_at = now_utc_iso()

    for factor in ALL_FACTORS:
        if factor not in panel.columns:
            continue
        for direction in (+1, -1):
            events = _factor_events(panel, factor, direction).to_numpy()
            base = {
                "factor": factor,
                "factor_label": ALL_FACTORS[factor],
                "dimension": "momentum" if factor in OLD_FACTORS else NEW_FACTORS[factor]["dim"],
                "is_new": factor not in OLD_FACTORS,
                "direction": direction,
                "benchmark": BENCH,
                "horizon": HORIZON,
                "quantile_threshold": HIGH_Q if direction > 0 else LOW_Q,
                "fetched_at": fetched_at,
            }
            for period, seg in (("IS1", seg_is1), ("IS2", seg_is2)):
                for state_name, state_mask in (
                    ("all", np.ones(len(panel), dtype=bool)),
                    ("trend_bull", state_trend == "trend_bull"),
                    ("trend_bear", state_trend == "trend_bear"),
                    ("disp_high", state_disp == "disp_high"),
                    ("disp_low", state_disp == "disp_low"),
                ):
                    row = _pooled_row(
                        values, seg & state_mask & events, dates,
                        factor=factor, direction=direction, base=base, state=state_name,
                    )
                    if row is None:
                        continue
                    row["period"] = period
                    rows.append(row)

    df = pd.DataFrame(rows)
    if df.empty:
        return {"status": "no_rows"}

    # ---- 准入判定：只看 state=all 的两个子区间 ----
    df["passed"] = False
    df["reason"] = ""
    for (factor, direction), sub in df[df["state"] == "all"].groupby(["factor", "direction"]):
        idx = sub.index
        n1 = sub.loc[sub["period"] == "IS1", "n_samples"]
        n2 = sub.loc[sub["period"] == "IS2", "n_samples"]
        w1 = sub.loc[sub["period"] == "IS1", "win_rate"]
        w2 = sub.loc[sub["period"] == "IS2", "win_rate"]
        n1v = int(n1.iloc[0]) if len(n1) else 0
        n2v = int(n2.iloc[0]) if len(n2) else 0
        w1v = float(w1.iloc[0]) if len(w1) and pd.notna(w1.iloc[0]) else np.nan
        w2v = float(w2.iloc[0]) if len(w2) and pd.notna(w2.iloc[0]) else np.nan
        diff = (w1v - w2v) * 100.0 if not (np.isnan(w1v) or np.isnan(w2v)) else np.nan

        reasons = []
        if n1v < MIN_EVENTS:
            reasons.append(f"IS1 events {n1v} < {MIN_EVENTS}")
        if n2v < MIN_EVENTS:
            reasons.append(f"IS2 events {n2v} < {MIN_EVENTS}")
        if np.isnan(diff):
            reasons.append("胜率缺失")
        elif abs(diff) > MAX_WIN_DIFF_PP:
            reasons.append(f"两段胜率差 {diff:+.1f}pp 超 {MAX_WIN_DIFF_PP:.0f}pp")
        df.loc[idx, "win_diff_pp"] = round(diff, 2) if not np.isnan(diff) else np.nan
        df.loc[idx, "passed"] = not reasons
        df.loc[idx, "reason"] = "；".join(reasons) if reasons else "两段样本充足且胜率稳定"

    df["year"] = df["period"].map({"IS1": 2022, "IS2": 2024}).astype(int)

    # ---- 同源相关矩阵 ----
    corr_df = _correlation_matrix(panel)

    if persist:
        cols = [
            "factor", "factor_label", "dimension", "is_new", "direction", "period", "state",
            "benchmark", "horizon", "quantile_threshold", "n_samples", "mean_excess",
            "median_excess", "p10", "p25", "p75", "p90", "std_excess", "win_rate",
            "win_diff_pp", "passed", "reason", "date_min", "date_max", "fetched_at", "year",
        ]
        out = df[[c for c in cols if c in df.columns]].copy()
        out["win_diff_pp"] = pd.to_numeric(out["win_diff_pp"], errors="coerce")
        for year, chunk in out.groupby("year"):
            upsert_year_partition(
                chunk, "findings", FACTOR_DATASET,
                pk=("factor", "direction", "period", "state"), source="p5.diagnostics",
            )
        if not corr_df.empty:
            corr_df["year"] = 2024
            upsert_year_partition(
                corr_df, "findings", CORR_DATASET,
                pk=("factor_a", "factor_b"), source="p5.diagnostics",
            )

    assert_screening_scope(df.assign(trade_date=df["date_max"]), purpose="compute_diagnostics:output")

    qualified = _qualified_factors(df, corr_df)
    return {
        "status": "ok",
        "rows": int(len(df)),
        "factors": len(ALL_FACTORS),
        "periods": ["IS1", "IS2"],
        "states": sorted(df["state"].unique().tolist()),
        "qualified": qualified,
        "correlation_rows": int(len(corr_df)),
        "is_scope": {"start": IS1_START, "end": IS_END},
        "criteria": {"min_events": MIN_EVENTS, "max_win_diff_pp": MAX_WIN_DIFF_PP,
                     "corr_threshold": CORR_THRESHOLD},
    }


def _correlation_matrix(panel: pd.DataFrame) -> pd.DataFrame:
    """逐日横截面 Spearman 秩相关，再按日取均值。

    口径：同一天、同一 (caliber, level) 内的板块之间做秩相关（截面样本 10~125 个），
    再把所有交易日的相关系数取均值。这样衡量的是「两个因子是否在告诉我们同一件事
    ——哪些板块强」，而不是它们在时间上的同涨同跌。
    """
    factors = [f for f in ALL_FACTORS if f in panel.columns]
    if len(factors) < 2:
        return pd.DataFrame()

    per_day: list[pd.DataFrame] = []
    for (_caliber, _level, _day), sub in panel.groupby(
        ["caliber", "level", "trade_date"], observed=True
    ):
        if len(sub) < 5:
            continue
        corr = sub[factors].corr(method="spearman", min_periods=5)
        per_day.append(corr)

    if not per_day:
        return pd.DataFrame()

    # 逐对取均值（不同日期的 NaN 自动跳过）
    stacked = np.stack([c.to_numpy(dtype=float) for c in per_day])  # (days, k, k)
    avg = np.nanmean(stacked, axis=0)
    counts = np.sum(np.isfinite(stacked), axis=0)

    rows = []
    for i, a in enumerate(factors):
        for j in range(i + 1, len(factors)):
            b = factors[j]
            v = avg[i, j]
            if not np.isfinite(v):
                continue
            rows.append({
                "factor_a": a,
                "factor_b": b,
                "rho": round(float(v), 4),
                "abs_rho": round(abs(float(v)), 4),
                "n_cross_sections": int(counts[i, j]),
                "same_source": bool(abs(float(v)) > CORR_THRESHOLD),
                "a_is_new": a not in OLD_FACTORS,
                "b_is_new": b not in OLD_FACTORS,
                "fetched_at": now_utc_iso(),
            })
    return pd.DataFrame(rows)


def _qualified_factors(df: pd.DataFrame, corr_df: pd.DataFrame) -> dict[str, Any]:
    """体检结论：新因子要过准入 + 不与旧因子同源，才有资格进 V2。

    方向取「过了准入的两个方向里，IS 两段平均胜率更高的那个」——这是 IS 段内的
    显式选择规则（不是逐因子挑好看的），规则本身写进 DESIGN。
    """
    accepted = []
    for factor in NEW_FACTORS:
        sub = df[(df["factor"] == factor) & (df["state"] == "all")]
        passed_dirs = sorted(sub.loc[sub["passed"], "direction"].unique().tolist())
        if not passed_dirs:
            accepted.append({"factor": factor, "ok": False, "reason": "两个方向都未过准入门槛"})
            continue
        best_dir, best_win = None, -1.0
        for d in passed_dirs:
            w = sub[(sub["direction"] == d)].loc[lambda x: x["period"].isin(["IS1", "IS2"]), "win_rate"]
            if w.empty:
                continue
            avg = float(np.nanmean(w.to_numpy(dtype=float)))
            if avg > best_win:
                best_dir, best_win = d, avg
        same = []
        if not corr_df.empty:
            a_is_this = corr_df["factor_a"] == factor
            b_is_this = corr_df["factor_b"] == factor
            # 配对的「另一方」是否为旧因子——同源判定的对象只能是旧因子
            other_is_old = np.where(
                a_is_this.to_numpy(),
                ~corr_df["b_is_new"].to_numpy(dtype=bool),
                ~corr_df["a_is_new"].to_numpy(dtype=bool),
            )
            hits = corr_df[
                corr_df["same_source"].to_numpy(dtype=bool)
                & (a_is_this | b_is_this).to_numpy(dtype=bool)
                & other_is_old
            ]
            same = hits.apply(
                lambda r: r["factor_b"] if r["factor_a"] == factor else r["factor_a"], axis=1
            ).tolist()
        if same:
            accepted.append({
                "factor": factor, "ok": False, "direction": int(best_dir),
                "reason": f"与既有因子同源（|ρ|>{CORR_THRESHOLD}）：{', '.join(sorted(set(same)))}",
            })
        else:
            accepted.append({
                "factor": factor, "ok": True, "direction": int(best_dir),
                "avg_win_rate": round(best_win, 4),
                "reason": "过准入且不与旧因子同源",
            })
    ok = [a for a in accepted if a.get("ok")]
    return {
        "table": accepted,
        "passed": [a["factor"] for a in ok],
        "direction_map": {a["factor"]: a["direction"] for a in ok},
    }
