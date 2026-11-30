"""P6 升级版准入门禁与基本面因子体检（Layer 5：``data/findings/p6_diagnostic_*``）。

P5 的教训：旧准入条只看「样本量 + 两段稳定性」，导致多个近随机因子
（甚至最优方向胜率 < 48%）通过体检并进入 V2，把有效信号摊薄了。
P6 因此加了第 3 条硬门槛。

四条门禁（预注册，仅在 IS 段 2020-01-02 ~ 2024-06-30 执行）
------------------------------------------------------------
1. IS1 与 IS2 两段 ``pooled_events`` 均 ≥ 30；
2. 两段胜率差 ``|diff| ≤ 10pp``；
3. **IS 全段合并胜率的 Wilson 95% 置信下界 > 50.0%**（单侧显著优于抛硬币）；
4. 与既有已入模因子横截面 ``|ρ| ≤ 0.6``（不同源重复）。

Wilson 下界
-----------
``p̂ = k/n``，``z = 1.96``：

    lower = [p̂ + z²/(2n) − z·√(p̂(1−p̂)/n + z²/(4n²))] / (1 + z²/n)

为什么不用正态近似（``p̂ − 1.96·√(p̂(1−p̂)/n)``）：n 小或 p̂ 接近 0/1 时它会跑出 [0,1]，
Wilson 不会。而且这里 n 可能只有几十，正态近似不可靠。

【已知局限，必须披露，不得据此回改门禁】
------------------------------------------
事件是**逐日横截面**产生的，高度自相关（昨日触发的板块今日大概率仍触发）。
Wilson 假设独立伯努利试验——名义 n 数千时，独立信息量远小于此，
因此下界会**偏松**、门禁比设计值更宽松。

处理：a) 在 DESIGN 里强制声明；b) 体检表同时给出「按月非重叠事件」重算的
胜率与 n 作参考列；c) **判定仍以预注册的日频口径执行**，参考列只披露、
不参与判定、不触发回改。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition, upsert_year_partition
from .signal_stats import _event_mask, _stats
from .signals import HIGH_Q, LOW_Q, build_signal_panel
from .splits import IS1_END, IS1_START, IS2_START, IS_END, assert_screening_scope, clip

logger = get_logger(__name__)

FACTOR_DATASET = "p6_diagnostic_factors"
CORR_DATASET = "p6_diagnostic_corr"

BENCH = "000300"
HORIZON = 20
MIN_EVENTS = 30
MAX_WIN_DIFF_PP = 10.0
WILSON_Z = 1.96
WILSON_FLOOR = 0.50
CORR_THRESHOLD = 0.6

# P4/P5 既有 4 个强度因子（P5 已入模）
OLD_FACTORS: dict[str, str] = {
    "q_ret20": "20 日动量分位",
    "q_ret60": "60 日动量分位",
    "q_up": "上涨占比分位",
    "q_nh20": "20 日新高占比分位",
}

# P6 新增 6 个基本面景气因子（先验均为 +1：景气越高越好）
NEW_FACTORS: dict[str, dict[str, str]] = {
    "q_rev_yoy": {"label": "营收同比分位", "dim": "growth", "prior": "+1 营收增速越高越好"},
    "q_np_yoy": {"label": "扣非净利同比分位", "dim": "growth", "prior": "+1 利润增速越高越好"},
    "q_rev_accel": {"label": "营收同比加速度分位", "dim": "growth", "prior": "+1 边际改善"},
    "q_roe": {"label": "年化 ROE 分位", "dim": "quality", "prior": "+1 盈利质量越高越好"},
    "q_ocf": {"label": "经营现金流/净利分位", "dim": "quality", "prior": "+1 现金流质量越好越好"},
    "q_fcst": {"label": "预告正面占比分位", "dim": "catalyst", "prior": "+1 正面预告越多越好"},
}

ALL_FACTORS: dict[str, str] = {**OLD_FACTORS, **{k: v["label"] for k, v in NEW_FACTORS.items()}}


# ------------------------------------------------------------------ Wilson
def wilson_lower_bound(k: int, n: int, z: float = WILSON_Z) -> float:
    """二项比例的 Wilson 置信下界。n=0 返回 0。"""
    if n <= 0:
        return 0.0
    k = max(0, min(int(k), int(n)))
    p = k / n
    denom = 1.0 + z * z / n
    centre = p + z * z / (2.0 * n)
    margin = z * np.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n))
    return float((centre - margin) / denom)


# ------------------------------------------------------------------ 面板
def build_p6_panel(*, clip_is: bool = True) -> tuple[pd.DataFrame, dict[str, Any]]:
    """信号面板 + 基本面景气因子，默认裁到 IS 段。"""
    panel, meta = build_signal_panel()
    if panel.empty:
        return panel, {"status": meta.get("status", "empty_panel")}

    fund = read_dataset("board_fundamental", "research", date_col="trade_date")
    if fund.empty:
        return pd.DataFrame(), {"status": "missing_board_fundamental"}

    keep = ["trade_date", "board_id"] + [c for c in NEW_FACTORS if c in fund.columns]
    merged = panel.merge(fund[keep], on=["trade_date", "board_id"], how="left", validate="one_to_one")

    if clip_is:
        merged = clip(merged, "IS")
        assert_screening_scope(merged, purpose="build_p6_panel")
    return merged, {
        "status": "ok",
        "rows": int(len(merged)),
        "last_date": str(merged["trade_date"].max()),
        "is_clipped": bool(clip_is),
    }


def _events(panel: pd.DataFrame, factor: str, direction: int) -> np.ndarray:
    q = panel[factor]
    flag = (q >= HIGH_Q) if direction > 0 else (q <= LOW_Q)
    flag = flag.fillna(False).astype(bool)
    ev = flag.groupby(panel["board_id"], observed=True).transform(_event_mask).fillna(False).astype(bool)
    return ev.to_numpy()


def _monthly_subset(panel: pd.DataFrame, mask: np.ndarray, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """按月非重叠抽样：同一板块同一自然月只保留第一个事件。

    日频事件高度自相关，直接拿去算置信区间会严重高估信息量。这里给出参考列，
    **不参与门禁判定**。
    """
    if mask.sum() == 0:
        return np.array([]), np.array([])
    sub = panel.loc[mask, ["board_id", "trade_date"]].copy()
    sub["month"] = sub["trade_date"].str[:7]
    sub["val"] = values[mask]
    first = sub.drop_duplicates(["board_id", "month"], keep="first")
    return first["val"].to_numpy(dtype=float), first["board_id"].to_numpy()


def compute_p6_diagnostics(
    *,
    persist: bool = True,
    caliber: str | None = None,
    level: str | None = None,
    use_monthly_wilson: bool = False,
) -> dict[str, Any]:
    """升级版因子门禁体检。

    * 传入 ``caliber`` / ``level`` 时，严格在单一板块池内独立检验，避免跨口径伪样本池化；
    * ``use_monthly_wilson=True`` 时改用按月非重叠 ``monthly_wilson_lb`` 判门禁，消除日频自相关虚增。
    """
    panel, meta = build_p6_panel(clip_is=True)
    if panel.empty:
        return {"status": meta.get("status", "empty_panel")}
    if caliber and "caliber" in panel.columns:
        panel = panel[panel["caliber"] == caliber]
    if level and "level" in panel.columns:
        panel = panel[panel["level"] == level]
    if panel.empty:
        return {"status": "empty_panel"}

    col = f"excess_{BENCH}_{HORIZON}"
    if col not in panel.columns:
        return {"status": "missing_forward_excess"}

    panel = panel.sort_values(["board_id", "trade_date"]).reset_index(drop=True)
    values = panel[col].to_numpy(dtype=float)
    dates = panel["trade_date"].to_numpy()
    seg1 = (dates >= IS1_START) & (dates <= IS1_END)
    seg2 = (dates >= IS2_START) & (dates <= IS_END)
    seg_is = seg1 | seg2
    fetched_at = now_utc_iso()

    rows: list[dict[str, Any]] = []
    for factor in ALL_FACTORS:
        if factor not in panel.columns:
            continue
        for direction in (+1, -1):
            ev = _events(panel, factor, direction)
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
            per_seg = {}
            for name, seg in (("IS1", seg1), ("IS2", seg2)):
                m = seg & ev & np.isfinite(values)
                if m.sum() == 0:
                    per_seg[name] = {"n": 0, "win": np.nan, "mean": np.nan}
                    continue
                st = _stats(values[m])
                per_seg[name] = {"n": int(st["n_samples"]), "win": float(st["win_rate"]),
                                 "mean": float(st["mean_excess"])}

            # IS 合并：Wilson 门禁的判定样本
            m_all = seg_is & ev & np.isfinite(values)
            n_all = int(m_all.sum())
            wins_all = int((values[m_all] > 0).sum()) if n_all else 0
            win_all = wins_all / n_all if n_all else np.nan
            lb = wilson_lower_bound(wins_all, n_all)

            # 参考列：按月非重叠
            vals_m, _ = _monthly_subset(panel, m_all, values)
            n_m = int(vals_m.size)
            wins_m = int((vals_m > 0).sum()) if n_m else 0
            win_m = wins_m / n_m if n_m else np.nan
            lb_m = wilson_lower_bound(wins_m, n_m)

            diff = (
                (per_seg["IS1"]["win"] - per_seg["IS2"]["win"]) * 100.0
                if np.isfinite(per_seg["IS1"]["win"]) and np.isfinite(per_seg["IS2"]["win"])
                else np.nan
            )

            reasons = []
            if per_seg["IS1"]["n"] < MIN_EVENTS:
                reasons.append(f"IS1 events {per_seg['IS1']['n']} < {MIN_EVENTS}")
            if per_seg["IS2"]["n"] < MIN_EVENTS:
                reasons.append(f"IS2 events {per_seg['IS2']['n']} < {MIN_EVENTS}")
            if not np.isfinite(diff):
                reasons.append("胜率缺失")
            elif abs(diff) > MAX_WIN_DIFF_PP:
                reasons.append(f"两段胜率差 {diff:+.1f}pp 超 {MAX_WIN_DIFF_PP:.0f}pp")
            gate_lb = lb_m if use_monthly_wilson else lb
            if not (gate_lb > WILSON_FLOOR):
                label_lb = "月频非重叠 Wilson95 下界" if use_monthly_wilson else "Wilson95 下界"
                reasons.append(f"{label_lb} {gate_lb:.3f} ≤ {WILSON_FLOOR:.2f}")

            # 日期边界：让「只用 IS 段」这件事可被外部审计（而不是只靠代码自觉）
            if n_all:
                d_min = str(pd.Series(dates[m_all]).min())
                d_max = str(pd.Series(dates[m_all]).max())
            else:
                d_min, d_max = None, None

            rows.append({
                **base,
                "date_min": d_min, "date_max": d_max,
                "is1_n": per_seg["IS1"]["n"], "is1_win": per_seg["IS1"]["win"],
                "is1_mean": per_seg["IS1"]["mean"],
                "is2_n": per_seg["IS2"]["n"], "is2_win": per_seg["IS2"]["win"],
                "is2_mean": per_seg["IS2"]["mean"],
                "is_n": n_all, "is_wins": wins_all, "is_win": win_all,
                "wilson_lb": round(lb, 6),
                "monthly_n": n_m, "monthly_win": win_m, "monthly_wilson_lb": round(lb_m, 6),
                "win_diff_pp": round(diff, 2) if np.isfinite(diff) else np.nan,
                "passed_sampling": bool(per_seg["IS1"]["n"] >= MIN_EVENTS and per_seg["IS2"]["n"] >= MIN_EVENTS),
                "passed_stability": bool(np.isfinite(diff) and abs(diff) <= MAX_WIN_DIFF_PP),
                "passed_wilson": bool(gate_lb > WILSON_FLOOR),
                "passed": not reasons,
                "reason": "；".join(reasons) if reasons else "四条门禁全部通过（同源检查见相关矩阵）",
            })

    df = pd.DataFrame(rows)
    if df.empty:
        return {"status": "no_rows"}

    corr = _corr_matrix(panel)

    # 第 4 条：与既有已入模因子同源 → 一票否决
    for i, row in df.iterrows():
        if not row["passed"]:
            continue
        same = _same_source(corr, row["factor"])
        if same:
            df.at[i, "passed"] = False
            df.at[i, "reason"] = f"与既有因子同源（|ρ|>{CORR_THRESHOLD}）：{', '.join(same)}"

    df["year"] = 2024
    if persist:
        cols = [
            "factor", "factor_label", "dimension", "is_new", "direction",
            "is1_n", "is1_win", "is1_mean", "is2_n", "is2_win", "is2_mean",
            "is_n", "is_wins", "is_win", "wilson_lb", "date_min", "date_max",
            "monthly_n", "monthly_win", "monthly_wilson_lb",
            "win_diff_pp", "quantile_threshold", "benchmark", "horizon",
            "passed_sampling", "passed_stability", "passed_wilson", "passed", "reason",
            "fetched_at", "year",
        ]
        out = df[[c for c in cols if c in df.columns]].copy()
        replace_year_partition(
            out.drop(columns=["year"]).assign(year=2024), "findings", FACTOR_DATASET,
            pk=("factor", "direction"), source="p6.diagnostics",
        )
        if not corr.empty:
            replace_year_partition(
                corr.assign(year=2024), "findings", CORR_DATASET,
                pk=("factor_a", "factor_b"), source="p6.diagnostics",
            )

    qualified = _qualify(df, corr)
    return {
        "status": "ok",
        "rows": int(len(df)),
        "factors": len(ALL_FACTORS),
        "qualified": qualified,
        "correlation_rows": int(len(corr)),
        "gate": {
            "min_events": MIN_EVENTS,
            "max_win_diff_pp": MAX_WIN_DIFF_PP,
            "wilson_z": WILSON_Z,
            "wilson_floor": WILSON_FLOOR,
            "corr_threshold": CORR_THRESHOLD,
        },
        "is_scope": {"start": IS1_START, "end": IS_END},
    }


def _corr_matrix(panel: pd.DataFrame) -> pd.DataFrame:
    factors = [f for f in ALL_FACTORS if f in panel.columns]
    if len(factors) < 2:
        return pd.DataFrame()
    per_day = []
    for _key, sub in panel.groupby(["caliber", "level", "trade_date"], observed=True):
        if len(sub) < 5:
            continue
        per_day.append(sub[factors].corr(method="spearman", min_periods=5).to_numpy(dtype=float))
    if not per_day:
        return pd.DataFrame()
    stacked = np.stack(per_day)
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
                "factor_a": a, "factor_b": b,
                "rho": round(float(v), 4), "abs_rho": round(abs(float(v)), 4),
                "n_cross_sections": int(counts[i, j]),
                "same_source": bool(abs(float(v)) > CORR_THRESHOLD),
                "a_is_new": a not in OLD_FACTORS, "b_is_new": b not in OLD_FACTORS,
                "fetched_at": now_utc_iso(),
            })
    return pd.DataFrame(rows)


def _same_source(corr: pd.DataFrame, factor: str) -> list[str]:
    if corr.empty:
        return []
    a = corr["factor_a"] == factor
    b = corr["factor_b"] == factor
    other_is_old = np.where(a.to_numpy(), ~corr["b_is_new"].to_numpy(bool), ~corr["a_is_new"].to_numpy(bool))
    hits = corr[corr["same_source"].to_numpy(bool) & (a | b).to_numpy(bool) & other_is_old]
    return hits.apply(lambda r: r["factor_b"] if r["factor_a"] == factor else r["factor_a"], axis=1).tolist()


def _qualify(df: pd.DataFrame, corr: pd.DataFrame) -> dict[str, Any]:
    """按「两个方向都过门 → 取 IS 合并胜率更高者」定方向（规则写死在 DESIGN）。"""
    table = []
    for factor in NEW_FACTORS:
        sub = df[df["factor"] == factor]
        if sub.empty:
            table.append({"factor": factor, "ok": False, "reason": "无诊断数据"})
            continue
        passed = sub[sub["passed"]]
        if passed.empty:
            best = sub.sort_values("wilson_lb", ascending=False).iloc[0]
            table.append({
                "factor": factor, "ok": False,
                "reason": f"两方向均未过门（最高 Wilson 下界 {best['wilson_lb']:.3f}）",
                "wilson_lb": float(best["wilson_lb"]),
            })
            continue
        best = passed.sort_values("is_win", ascending=False).iloc[0]
        table.append({
            "factor": factor, "ok": True, "direction": int(best["direction"]),
            "is_win": float(best["is_win"]), "wilson_lb": float(best["wilson_lb"]),
            "monthly_win": float(best["monthly_win"]) if np.isfinite(best["monthly_win"]) else None,
            "reason": "四条门禁全部通过",
        })
    ok = [t for t in table if t.get("ok")]

    # 旧因子也必须在**同一套**门禁下重检——P6 的意义正在于此：
    # 若旧因子过不了 Wilson 下界，V3 就不该把它们塞回去
    old_table = []
    for factor in OLD_FACTORS:
        sub = df[df["factor"] == factor]
        if sub.empty:
            continue
        passed = sub[sub["passed"]]
        if passed.empty:
            best = sub.sort_values("wilson_lb", ascending=False).iloc[0]
            old_table.append({
                "factor": factor, "ok": False,
                "wilson_lb": float(best["wilson_lb"]),
                "is_win": float(best["is_win"]),
                "reason": f"两方向均未过门（最高 Wilson 下界 {best['wilson_lb']:.3f}）",
            })
            continue
        best = passed.sort_values("is_win", ascending=False).iloc[0]
        old_table.append({
            "factor": factor, "ok": True, "direction": int(best["direction"]),
            "is_win": float(best["is_win"]), "wilson_lb": float(best["wilson_lb"]),
            "reason": "四条门禁全部通过",
        })
    old_ok = [t for t in old_table if t.get("ok")]

    return {
        "table": table,
        "passed": [t["factor"] for t in ok],
        "direction_map": {t["factor"]: t["direction"] for t in ok},
        "old_table": old_table,
        "old_passed": [t["factor"] for t in old_ok],
        "old_direction_map": {t["factor"]: t["direction"] for t in old_ok},
    }
