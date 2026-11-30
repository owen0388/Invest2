"""P5 样本外验证（Layer 5：``data/findings/validation_*``）。

回答 P5 的核心问题 a：**A/W 是真信号还是幸存者？**

三件证据
--------
1. **静态 OOS 终评**：V1（P4 复合）在 ``2024-07 ~ 末日`` 一次性前推。规则全部来自 IS 段，
   OOS 段只评一次，评完不得改任何东西。
2. **walk-forward 逐窗前推**：24 个月训练窗 + 3 个月持有窗，步长 3 个月，共 20 窗。
   每窗只用「该窗起点之前」的数据定因子组合与方向，然后前推 3 个月，输出逐窗超额序列。
3. **1000 次随机对照**：为支撑 P99.2 的分辨率（Bonferroni 0.05/6），种子数从 P4 的 100
   提升到 1000。随机组合与复合组合用完全相同的轨、频率、成本、结算方式，唯一区别是
   「选板块」这一步换成均匀随机。

判定（P5 指令修订#2a，先写死再由数据执行）
------------------------------------------
「轮动路线继续」必须**同时**满足：

* a) 超额跑赢 Bonferroni 校正后的随机阈值 P99.2；
* b) 超额跑赢**等权持有该轨全部板块**。

只满足一条 → 降级为观察指标；两条都不满足 → 轮动作为主信号不成立。

P4 的教训不能忘：A/W 超额（+2.18pp）**低于**等权（+3.36pp）与单因子（+4.89pp），
「跑赢随机 P95」很大程度是随机组合高换手被成本吃垮的低换手假象。所以 (b) 不能省。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import upsert_year_partition
from .backtest import BASE_COST, TRACKS, BtContext, _board_ret, simulate
from .composite import _orthogonalize_cross_section, _rank_pct
from .diagnostics import ALL_FACTORS, _factor_events, build_diagnostic_panel
from .signal_stats import _stats
from .signals import HIGH_Q, LOW_Q
from .splits import (
    CRITERIA,
    OOSLeakError,
    RANDOM_PERCENTILE,
    RANDOM_SEED_COUNT,
    assert_no_lookahead,
    decide_route,
    walk_forward_windows,
)

logger = get_logger(__name__)

OOS_DATASET = "validation_oos"
RANDOM_DATASET = "validation_random"
WF_DATASET = "validation_walkforward"
VERDICT_DATASET = "validation_verdict"

BENCH = "000300"
WF_MIN_EVENTS = 30
WF_MAX_WIN_DIFF_PP = 10.0
WF_TOP = 3


# ------------------------------------------------------------------ 随机对照
def _percentile(values: np.ndarray, p: float) -> float | None:
    if values.size == 0:
        return None
    return round(float(np.percentile(values, p)), 4)


def random_distribution(
    ctx: BtContext, track: str, freq: str, segment: str, *, seeds: int = RANDOM_SEED_COUNT
) -> dict[str, Any]:
    """同一轨、同一频率、同一成本下的 1000 次随机选板分布。"""
    ann: list[float] = []
    exc: list[float] = []
    for seed in range(seeds):
        out = simulate(ctx, track, freq, variant="random", segment=segment, cost=BASE_COST, seed=seed)
        m = out.get("metrics") or {}
        if not m:
            continue
        ann.append(float(m["ann_return"]))
        if m.get("excess_ann_000300") is not None:
            exc.append(float(m["excess_ann_000300"]))
    a = np.array(ann, dtype=float)
    e = np.array(exc, dtype=float)
    return {
        "track": track,
        "freq": freq,
        "segment": segment,
        "seeds": int(a.size),
        "ann_mean": round(float(a.mean()), 4) if a.size else None,
        "ann_p05": _percentile(a, 5),
        "ann_p95": _percentile(a, 95),
        "ann_p99": _percentile(a, 99),
        "ann_p99_2": _percentile(a, RANDOM_PERCENTILE),
        "excess_mean": round(float(e.mean()), 4) if e.size else None,
        "excess_p05": _percentile(e, 5),
        "excess_p95": _percentile(e, 95),
        "excess_p99": _percentile(e, 99),
        "excess_p99_2": _percentile(e, RANDOM_PERCENTILE),
        "seed_from": 0,
        "seed_to": seeds - 1,
        "fetched_at": now_utc_iso(),
    }


# ------------------------------------------------------------------ 静态 OOS
def evaluate_oos(ctx: BtContext, *, tracks: tuple[str, ...] = ("A", "B", "C"),
                 freqs: tuple[str, ...] = ("W", "M"), seeds: int = RANDOM_SEED_COUNT) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    randoms: list[dict[str, Any]] = []
    for track in tracks:
        for freq in freqs:
            comp = simulate(ctx, track, freq, variant="composite", segment="OOS", cost=BASE_COST)
            eq = simulate(ctx, track, freq, variant="equal", segment="OOS", cost=BASE_COST)
            sf = simulate(ctx, track, freq, variant="single_factor", segment="OOS", cost=BASE_COST)
            if not comp.get("metrics"):
                continue
            rnd = random_distribution(ctx, track, freq, "OOS", seeds=seeds)
            randoms.append(rnd)

            cm = comp["metrics"]
            em = eq.get("metrics") or {}
            sm = sf.get("metrics") or {}
            exc_c = cm.get("excess_ann_000300")
            exc_e = em.get("excess_ann_000300")
            beat_random = (
                exc_c is not None and rnd.get("excess_p99_2") is not None and exc_c > rnd["excess_p99_2"]
            )
            beat_equal = exc_c is not None and exc_e is not None and exc_c > exc_e
            rows.append({
                "track": track,
                "freq": freq,
                "segment": "OOS",
                "periods": cm.get("periods"),
                "ann_return": cm.get("ann_return"),
                "excess_ann_000300": exc_c,
                "excess_ann_000985": cm.get("excess_ann_000985"),
                "max_drawdown": cm.get("max_drawdown"),
                "sharpe": cm.get("sharpe"),
                "avg_turnover": cm.get("avg_turnover"),
                "equal_ann": em.get("ann_return"),
                "equal_excess_000300": exc_e,
                "single_factor_excess_000300": sm.get("excess_ann_000300"),
                "random_excess_mean": rnd.get("excess_mean"),
                "random_excess_p95": rnd.get("excess_p95"),
                "random_excess_p99_2": rnd.get("excess_p99_2"),
                "beat_random_p99_2": bool(beat_random),
                "beat_equal_weight": bool(beat_equal),
                "pass_dual": bool(beat_random and beat_equal),
                "n_seeds": rnd.get("seeds"),
                "fetched_at": now_utc_iso(),
            })
    return {"rows": rows, "random": randoms}


# ------------------------------------------------------------------ walk-forward
def _window_factor_selection(
    panel: pd.DataFrame,
    train_start: str,
    train_end: str,
    *,
    candidates: list[str],
    hold_start: str | None = None,
) -> dict[str, int]:
    """只用训练窗内的数据定「因子集合 + 方向」。

    稳定性判定用训练窗的前后半段（各约 12 个月）代替 P4 的 IS1/IS2 两段，
    门槛沿用 P4：两段 pooled events ≥ 30 且 |胜率差| ≤ 10pp。

    守卫说明：walk-forward 用 ``assert_no_lookahead``（数据必须早于 hold_start），
    **不是** ``assert_screening_scope``（IS_END）。原因见 ``docs/P5_DESIGN.md`` §1.2：
    walk-forward 是预先声明的逐窗自适应协议，后段窗口的训练数据按设计就跨过 IS_END；
    真正要禁止的是前视。静态筛选（诊断矩阵 / V2 选因子）仍受 IS_END 约束。
    """
    sub = panel[(panel["trade_date"] >= train_start) & (panel["trade_date"] <= train_end)].copy()
    if sub.empty:
        return {}

    effective_hold = hold_start or (
        (pd.Timestamp(train_end) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    )
    if train_end >= effective_hold:
        raise OOSLeakError(
            f"walk_forward 训练窗 {train_start}~{train_end} 越过了持有窗起点 {effective_hold}"
        )
    assert_no_lookahead(sub, hold_start=effective_hold,
                        purpose=f"walk_forward 训练窗 {train_start}~{train_end}")

    dates = sorted(sub["trade_date"].unique())
    mid = dates[len(dates) // 2]
    first = sub[sub["trade_date"] < mid]
    second = sub[sub["trade_date"] >= mid]
    col = f"excess_{BENCH}_20"
    if col not in sub.columns:
        return {}

    picked: dict[str, int] = {}
    for factor in candidates:
        if factor not in sub.columns:
            continue
        best_dir, best_win = None, -1.0
        for direction in (+1, -1):
            e1 = _factor_events(first, factor, direction).to_numpy()
            e2 = _factor_events(second, factor, direction).to_numpy()
            v1 = first[col].to_numpy(dtype=float)
            v2 = second[col].to_numpy(dtype=float)
            m1 = e1 & np.isfinite(v1)
            m2 = e2 & np.isfinite(v2)
            if m1.sum() < WF_MIN_EVENTS or m2.sum() < WF_MIN_EVENTS:
                continue
            s1, s2 = _stats(v1[m1]), _stats(v2[m2])
            diff = abs(float(s1["win_rate"]) - float(s2["win_rate"])) * 100.0
            if diff > WF_MAX_WIN_DIFF_PP:
                continue
            avg = (float(s1["win_rate"]) + float(s2["win_rate"])) / 2.0
            if avg > best_win:
                best_dir, best_win = direction, avg
        if best_dir is not None:
            picked[factor] = int(best_dir)
    return picked


def _composite_cross_section(sub: pd.DataFrame, factor_dirs: dict[str, int]) -> pd.Series:
    """在某一日的横截面上按 P4 同款流程（z-score → Gram-Schmidt → rank → 等权）合成。"""
    cols = [f for f in factor_dirs if f in sub.columns]
    if not cols or sub.empty:
        return pd.Series(dtype=float, index=sub.index)
    mat = sub[cols].to_numpy(dtype=float)
    mu = np.nanmean(mat, axis=0)
    sd = np.nanstd(mat, axis=0)
    sd[sd < 1e-12] = 1.0
    z = (mat - mu) / sd
    z = z * np.array([float(factor_dirs[c]) for c in cols])
    orth = _orthogonalize_cross_section(z)
    ranks = np.column_stack([_rank_pct(orth[:, j]) for j in range(orth.shape[1])])
    composite = np.nanmean(ranks, axis=1)
    return pd.Series(composite, index=sub.index)


def walk_forward(
    ctx: BtContext,
    panel: pd.DataFrame,
    *,
    track: str = "A",
    candidates: list[str] | None = None,
    top_n: int = WF_TOP,
    seeds: int = RANDOM_SEED_COUNT,
) -> dict[str, Any]:
    """24 个月训练 + 3 个月持有的逐窗前推，返回逐窗超额与随机零分布。"""
    spec = TRACKS[track]
    universe = ctx.tracks[track]
    candidates = candidates or list(ALL_FACTORS)

    data_end = str(panel["trade_date"].max())
    windows = walk_forward_windows(ctx.dates, data_end=data_end)
    if not windows:
        return {"status": "no_window", "windows": []}

    # 该轨对应的口径/层级，用来在面板里取横截面
    caliber = "csi_exact" if spec["caliber"] == "csi_exact" else "sw_upper_bound"
    level = spec["level"]
    cal_panel = panel[(panel["caliber"] == caliber) & (panel["level"] == level)]

    rows: list[dict[str, Any]] = []
    for win in windows:
        dirs = _window_factor_selection(
            cal_panel, win.train_start, win.train_end,
            candidates=candidates, hold_start=win.hold_start,
        )
        hold_rows = cal_panel[cal_panel["trade_date"] == win.hold_start]
        hold_rows = hold_rows[hold_rows["board_id"].isin(universe)].sort_values("board_id")

        picked: list[str] = []
        if dirs and not hold_rows.empty:
            comp = _composite_cross_section(hold_rows, dirs)
            order = comp.dropna().sort_values(ascending=False)
            picked = list(order.index.map(lambda i: hold_rows.at[i, "board_id"])[:top_n])

        if picked:
            rets = [_board_ret(ctx, b, win.hold_start, win.hold_end) for b in picked]
            port = float(np.mean(rets))
        else:
            port = 0.0

        eq_rets = [_board_ret(ctx, b, win.hold_start, win.hold_end) for b in universe]
        equal = float(np.mean(eq_rets)) if eq_rets else 0.0

        b0 = ctx.bench[BENCH].get(win.hold_start)
        b1 = ctx.bench[BENCH].get(win.hold_end)
        bench = float(b1 / b0 - 1.0) if b0 and b1 else 0.0

        rows.append({
            "track": track,
            "window": win.index,
            "train_start": win.train_start,
            "train_end": win.train_end,
            "hold_start": win.hold_start,
            "hold_end": win.hold_end,
            "hold_in_oos": win.oos,
            "factors_used": ",".join(f"{k}:{v:+d}" for k, v in sorted(dirs.items())),
            "n_factors": len(dirs),
            "selected": ",".join(picked),
            "n_selected": len(picked),
            "port_return": round(port, 6),
            "equal_return": round(equal, 6),
            "bench_return": round(bench, 6),
            "excess_vs_bench": round(port - bench, 6),
            "excess_vs_equal": round(port - equal, 6),
            "fetched_at": now_utc_iso(),
            "year": int(win.hold_start[:4]),
        })

    wf = pd.DataFrame(rows)

    # 随机零分布：同一批窗口，只把「选板块」换成随机 top_n
    rng = np.random.default_rng(20240701)
    null_means = np.empty(seeds, dtype=float)
    for s in range(seeds):
        per_window = []
        for win in windows:
            k = min(top_n, len(universe))
            picks = rng.choice(len(universe), size=k, replace=False)
            per_window.append(float(np.mean([_board_ret(ctx, universe[i], win.hold_start, win.hold_end) for i in picks])))
        # 与实测同口径：逐窗相对基准的超额，再取均值
        bench_means = []
        for win in windows:
            b0 = ctx.bench[BENCH].get(win.hold_start)
            b1 = ctx.bench[BENCH].get(win.hold_end)
            bench_means.append(float(b1 / b0 - 1.0) if b0 and b1 else 0.0)
        null_means[s] = float(np.mean(np.array(per_window) - np.array(bench_means)))

    oos_mask = wf["hold_in_oos"].to_numpy()
    return {
        "status": "ok",
        "track": track,
        "windows": rows,
        "n_windows": int(len(wf)),
        "n_oos_windows": int(oos_mask.sum()),
        "mean_excess_bench": round(float(wf["excess_vs_bench"].mean()), 4),
        "mean_excess_equal": round(float(wf["excess_vs_equal"].mean()), 4),
        "oos_mean_excess_bench": round(float(wf.loc[wf["hold_in_oos"], "excess_vs_bench"].mean()), 4) if oos_mask.any() else None,
        "oos_mean_excess_equal": round(float(wf.loc[wf["hold_in_oos"], "excess_vs_equal"].mean()), 4) if oos_mask.any() else None,
        "wf_win_rate": round(float((wf["excess_vs_bench"] > 0).mean()), 4),
        "random_null_mean": round(float(null_means.mean()), 4),
        "random_null_p99_2": _percentile(null_means, RANDOM_PERCENTILE),
        "seeds": seeds,
        "windows_meta": [w.as_dict() for w in windows],
    }


# ------------------------------------------------------------------ 汇总判定
def run_validation(
    ctx: BtContext, *, persist: bool = True, seeds: int = RANDOM_SEED_COUNT
) -> dict[str, Any]:
    panel, panel_meta = build_diagnostic_panel(clip_is=False)
    if panel.empty:
        return {"status": panel_meta.get("status", "empty_panel")}

    oos = evaluate_oos(ctx, seeds=seeds)
    wf = walk_forward(ctx, panel, track="A", seeds=seeds)

    oos_rows = pd.DataFrame(oos["rows"])
    rnd_rows = pd.DataFrame(oos["random"])
    wf_rows = pd.DataFrame(wf.get("windows", []))

    # 判定取 A/W：这是 P4 唯一跑赢随机 P95 的组合，也是本次要审的对象
    aw = oos_rows[(oos_rows["track"] == "A") & (oos_rows["freq"] == "W")]
    oos_beat_random = bool(aw["beat_random_p99_2"].iloc[0]) if not aw.empty else False
    oos_beat_equal = bool(aw["beat_equal_weight"].iloc[0]) if not aw.empty else False

    wf_p99 = wf.get("random_null_p99_2")
    wf_beat_random = bool(wf_p99 is not None and wf["mean_excess_bench"] > wf_p99)
    wf_beat_equal = bool(wf["mean_excess_equal"] > 0)

    decision = decide_route(
        oos_beat_random=oos_beat_random,
        oos_beat_equal=oos_beat_equal,
        wf_beat_random=wf_beat_random,
        wf_beat_equal=wf_beat_equal,
    )
    decision["track"] = "A"
    decision["freq"] = "W"
    decision["values"] = {
        "oos_excess_000300": float(aw["excess_ann_000300"].iloc[0]) if not aw.empty else None,
        "oos_equal_excess": float(aw["equal_excess_000300"].iloc[0]) if not aw.empty else None,
        "oos_random_p99_2": float(aw["random_excess_p99_2"].iloc[0]) if not aw.empty else None,
        "wf_mean_excess": wf.get("mean_excess_bench"),
        "wf_random_p99_2": wf_p99,
        "wf_mean_excess_equal": wf.get("mean_excess_equal"),
    }
    decision["fetched_at"] = now_utc_iso()

    if persist:
        if not oos_rows.empty:
            o = oos_rows.copy()
            o["year"] = 2026
            upsert_year_partition(o, "findings", OOS_DATASET, pk=("track", "freq", "segment"), source="p5.validation")
        if not rnd_rows.empty:
            r = rnd_rows.copy()
            r["year"] = 2026
            upsert_year_partition(r, "findings", RANDOM_DATASET, pk=("track", "freq", "segment"), source="p5.validation")
        if not wf_rows.empty:
            for year, chunk in wf_rows.groupby("year"):
                upsert_year_partition(
                    chunk, "findings", WF_DATASET, pk=("track", "window"), source="p5.validation"
                )
        v = pd.DataFrame([{
            "track": decision["track"],
            "freq": decision["freq"],
            "verdict": decision["verdict"],
            "verdict_label": decision["label"],
            "oos_beat_random": decision["oos"]["beat_random"],
            "oos_beat_equal": decision["oos"]["beat_equal"],
            "oos_pass": decision["oos"]["pass"],
            "wf_beat_random": decision["walk_forward"]["beat_random"],
            "wf_beat_equal": decision["walk_forward"]["beat_equal"],
            "wf_pass": decision["walk_forward"]["pass"],
            "random_percentile": CRITERIA.random_percentile,
            "random_seeds": CRITERIA.random_seeds,
            "bonferroni_alpha": CRITERIA.bonferroni_alpha,
            "fetched_at": decision["fetched_at"],
            "year": 2026,
        }])
        upsert_year_partition(v, "findings", VERDICT_DATASET, pk=("track", "freq"), source="p5.validation")

    return {
        "status": "ok",
        "decision": decision,
        "oos": oos["rows"],
        "random": oos["random"],
        "walk_forward": {k: v for k, v in wf.items() if k != "windows"},
        "wf_windows": wf.get("windows", []),
        "panel": panel_meta,
    }
