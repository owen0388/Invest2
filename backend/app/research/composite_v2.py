"""P5 第二版复合（V2）与 V1 / 对照组并列回测（Layer 5：``data/findings/backtest_v2``）。

V2 的唯一变化是**因子集合**（以及新因子的方向），其余一律照抄 P4：

============================  ================  ==========================
环节                          规则              V2 是否改动
============================  ================  ==========================
准入                          两段 events≥30    否（沿用同一门槛）
                              |胜率差|≤10pp
正交化                        逐日横截面         否
                              Gram-Schmidt
合成                          分位 rank 等权     否
三轨                          A/B/C 定义        否
成本                          0.1% + 两档敏感    否
对照组                        等权/随机/单因子   否
评估起点                      2020-01-02        否
============================  ================  ==========================

差异清单（写进验收报告第 8 问）由 ``rule_diff`` 现场比对生成——预期只出现
「因子集合」一项。若出现第二项，说明有人动了不该动的东西。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition
from .backtest import BASE_COST, SEGMENTS, TRACKS, BtContext, simulate
from .composite import FACTORS, _orthogonalize_cross_section, _rank_pct, evaluate_admission
from .diagnostics import NEW_FACTORS, OLD_FACTORS
from .validation import random_distribution

logger = get_logger(__name__)

V2_DATASET = "composite_v2"
BT_DATASET = "backtest_v2"

P5_SEGMENTS = ("IS1", "IS2", "OOS")
BENCH = "000300"

# V2 候选因子的「可用性」门槛：OOS 段至少要有这么多比例的非空值，否则 V2 在 OOS 段
# 直接算不出分数。这是**数据可用性**约束，不是按表现筛选——覆盖率与收益无关，
# 因此不构成 OOS 泄露。典型触发者：hk_hold 在 2024-08 后改季频（见 P5_DESIGN §3.1）。
MIN_OOS_COVERAGE = 0.60


def oos_coverage(panel: pd.DataFrame, factors: list[str]) -> dict[str, float]:
    """各因子在 OOS 段的非空占比。"""
    from .splits import OOS_START

    if panel.empty:
        return {f: 0.0 for f in factors}
    oos = panel[panel["trade_date"] >= OOS_START]
    if oos.empty:
        return {f: 0.0 for f in factors}
    return {f: float(oos[f].notna().mean()) if f in oos.columns else 0.0 for f in factors}


# ------------------------------------------------------------------ V2 合成
def build_composite_v2(
    panel: pd.DataFrame,
    factor_dirs: dict[str, int],
    *,
    persist: bool = True,
    dataset: str = V2_DATASET,
    source: str = "p5.composite_v2",
    tolerate_missing: bool = False,
    min_valid_factors: int | None = None,
    winsorize_mad: float | None = None,
) -> dict[str, Any]:
    """与 P4 ``build_composite`` 同一流程，只多了「方向」这一层符号。

    ``dataset`` / ``source`` 可覆写，P6 的 V3 复用同一段代码（规则一处不改）。
    支持 ``tolerate_missing``（有效因子 >= ceil(K/2) 即保留并中性填 0.5）与 ``winsorize_mad``。
    """
    from .composite import _winsorize_mad

    if not factor_dirs:
        return {"status": "no_factor", "stop": True}
    if panel.empty:
        return {"status": "empty_panel"}

    cols = list(factor_dirs)
    if min_valid_factors is not None:
        req = max(1, min(len(cols), int(min_valid_factors)))
    elif tolerate_missing:
        req = (len(cols) + 1) // 2
    else:
        req = len(cols)

    valid_cnt = panel[cols].notna().sum(axis=1)
    df = panel[valid_cnt >= req].copy()
    if df.empty:
        return {"status": "no_factor_values"}

    frames: list[pd.DataFrame] = []
    for (caliber, level, day), sub in df.groupby(["caliber", "level", "trade_date"], observed=True):
        sub = sub.sort_values("board_id")
        mat = sub[cols].to_numpy(dtype=float)
        row_valid = np.isfinite(mat).sum(axis=1)
        if winsorize_mad is not None:
            mat = _winsorize_mad(mat, n_mad=float(winsorize_mad))
        mu = np.nanmean(mat, axis=0)
        sd = np.nanstd(mat, axis=0)
        sd[~np.isfinite(sd) | (sd < 1e-12)] = 1.0
        z = (mat - mu) / sd
        z = z * np.array([float(factor_dirs[c]) for c in cols], dtype=float)
        orth = _orthogonalize_cross_section(z)
        ranks = np.column_stack([_rank_pct(orth[:, j]) for j in range(orth.shape[1])])
        if req < len(cols):
            ranks = np.where(np.isfinite(ranks), ranks, 0.5)
        composite = np.nanmean(ranks, axis=1)

        out = pd.DataFrame({
            "trade_date": day,
            "board_id": sub["board_id"].to_numpy(),
            "caliber": caliber,
            "level": level,
            "board_name": sub["name"].to_numpy(),
            "n_factors": len(cols),
            "valid_factors": row_valid.astype(int),
            "composite": composite,
        })
        out["composite_pct"] = _rank_pct(composite) if len(composite) > 1 else 1.0
        frames.append(out)

    result = pd.concat(frames, ignore_index=True)
    result["as_of_basis"] = (
        f"quantile_window=250;min_periods=60;orth=cross_section_gram_schmidt;"
        f"weights=equal({len(cols)});direction=signed"
    )
    result["factors_used"] = ",".join(f"{c}:{factor_dirs[c]:+d}" for c in cols)
    result["source"] = source
    result["fetched_at"] = now_utc_iso()
    result["year"] = result["trade_date"].str[:4].astype(int)

    if persist:
        cols_out = [
            "trade_date", "board_id", "caliber", "level", "board_name", "n_factors",
            "composite", "composite_pct", "factors_used", "as_of_basis", "source",
            "fetched_at", "year",
        ]
        for _year, chunk in result.groupby("year"):
            upsert_year_partition(
                chunk[cols_out], "findings", dataset,
                pk=("trade_date", "board_id"), source=source,
            )

    return {
        "status": "ok",
        "rows": int(len(result)),
        "factors": cols,
        "directions": factor_dirs,
        "factor_count": len(cols),
        "first_date": str(result["trade_date"].min()),
        "last_date": str(result["trade_date"].max()),
    }


# ------------------------------------------------------------------ 规则差异
def rule_diff(
    v1_factors: list[str], v2_dirs: dict[str, int], *, version: str = "V2"
) -> list[dict[str, Any]]:
    """新版复合相对 V1 的规则差异。预期只有「因子集合」一项。

    ``version`` 只影响文案（P5 用 V2、P6 用 V3），不影响判定。
    """
    diff: list[dict[str, Any]] = []
    if set(v1_factors) != set(v2_dirs):
        diff.append({
            "item": "factor_set",
            "v1": ",".join(sorted(v1_factors)),
            "new": ",".join(sorted(v2_dirs)),
            "note": f"{version} 因子集合含体检通过的新维度因子",
        })
    signed = {k: v for k, v in v2_dirs.items() if v != 1}
    if signed:
        diff.append({
            "item": "factor_direction",
            "v1": "全部 +1",
            "new": ",".join(f"{k}:{v:+d}" for k, v in sorted(signed.items())),
            "note": f"新因子方向由 IS 段诊断矩阵确定（旧因子仍为 +1）",
        })
    return diff


UNCHANGED_RULES = {
    "admission": "两段 pooled events≥30 且 |胜率差|≤10pp",
    "orthogonalization": "逐日横截面 Gram-Schmidt",
    "combination": "分位 rank 等权",
    "tracks": "A=csi L1 10选3 / B=csi L2 10选3 / C=sw L1 31选5",
    "cost": "基准 0.1% 单边 + 0.05%/0.15% 敏感性",
    "controls": "等权 / 随机(1000 固定种子) / 单因子 q_ret60",
    "eval_start": "2020-01-02",
    "benchmarks": "000300 与 000985 分别统计，不取平均",
}


# ------------------------------------------------------------------ 并列回测
def compare(
    v1_ctx: BtContext,
    v2_ctx: BtContext,
    *,
    v1_factors: list[str],
    v2_dirs: dict[str, int],
    segments: tuple[str, ...] = P5_SEGMENTS,
    persist: bool = True,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    fetched_at = now_utc_iso()

    rand_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
    for track in TRACKS:
        for freq in ("W", "M"):
            for segment in segments:
                outs = {
                    "V1": simulate(v1_ctx, track, freq, variant="composite", segment=segment, cost=BASE_COST),
                    "V2": simulate(v2_ctx, track, freq, variant="composite", segment=segment, cost=BASE_COST),
                    "等权": simulate(v1_ctx, track, freq, variant="equal", segment=segment, cost=BASE_COST),
                    "单因子": simulate(v1_ctx, track, freq, variant="single_factor", segment=segment, cost=BASE_COST),
                }
                if not outs["V2"].get("metrics"):
                    continue
                key = (track, freq, segment)
                if key not in rand_cache:
                    rand_cache[key] = random_distribution(v1_ctx, track, freq, segment)
                rnd = rand_cache[key]

                for name, out in outs.items():
                    m = out.get("metrics") or {}
                    if not m:
                        continue
                    rows.append({
                        "track": track,
                        "freq": freq,
                        "segment": segment,
                        "variant": name,
                        "periods": m.get("periods"),
                        "ann_return": m.get("ann_return"),
                        "excess_ann_000300": m.get("excess_ann_000300"),
                        "excess_ann_000985": m.get("excess_ann_000985"),
                        "max_drawdown": m.get("max_drawdown"),
                        "sharpe": m.get("sharpe"),
                        "avg_turnover": m.get("avg_turnover"),
                        "random_excess_p99_2": rnd.get("excess_p99_2"),
                        "random_excess_mean": rnd.get("excess_mean"),
                        "fetched_at": fetched_at,
                    })
                v1 = outs["V1"].get("metrics") or {}
                v2 = outs["V2"]["metrics"]
                rows.append({
                    "track": track,
                    "freq": freq,
                    "segment": segment,
                    "variant": "V2-V1",
                    "excess_ann_000300": round(
                        float(v2.get("excess_ann_000300") or 0) - float(v1.get("excess_ann_000300") or 0), 5
                    ),
                    "max_drawdown": None,
                    "sharpe": None,
                    "avg_turnover": None,
                    "periods": v2.get("periods"),
                    "ann_return": round(float(v2.get("ann_return") or 0) - float(v1.get("ann_return") or 0), 5),
                    "fetched_at": fetched_at,
                })

    df = pd.DataFrame(rows)
    if df.empty:
        return {"status": "no_rows"}

    passed = (
        df[df["variant"] == "V2"]
        .merge(df[df["variant"] == "等权"][["track", "freq", "segment", "excess_ann_000300"]],
               on=["track", "freq", "segment"], suffixes=("", "_equal"))
        .merge(df[df["variant"] == "V1"][["track", "freq", "segment", "excess_ann_000300"]],
               on=["track", "freq", "segment"], suffixes=("", "_v1"))
    )
    passed["beat_v1"] = passed["excess_ann_000300"] > passed["excess_ann_000300_v1"]
    passed["beat_equal"] = passed["excess_ann_000300"] > passed["excess_ann_000300_equal"]
    passed["beat_random_p99_2"] = passed["excess_ann_000300"] > passed["random_excess_p99_2"]
    passed["year"] = 2026
    passed["fetched_at"] = fetched_at

    if persist:
        for year, chunk in passed.groupby("year"):
            upsert_year_partition(
                chunk, "findings", BT_DATASET,
                pk=("track", "freq", "segment"), source="p5.composite_v2",
            )

    summary = passed[[
        "track", "freq", "segment", "excess_ann_000300", "excess_ann_000300_v1",
        "excess_ann_000300_equal", "random_excess_p99_2",
        "beat_v1", "beat_equal", "beat_random_p99_2",
    ]].to_dict("records")

    return {
        "status": "ok",
        "rows": int(len(df)),
        "segments": list(segments),
        "summary": summary,
        "v2_beats_v1": int(passed["beat_v1"].sum()),
        "v2_beats_equal": int(passed["beat_equal"].sum()),
        "v2_beats_random_p99_2": int(passed["beat_random_p99_2"].sum()),
        "n_combos": int(len(passed)),
        "rule_diff": rule_diff(v1_factors, v2_dirs),
        "unchanged_rules": UNCHANGED_RULES,
    }


def run_v2(
    *, panel: pd.DataFrame, admission: dict[str, Any], diagnostics: dict[str, Any], persist: bool = True
) -> dict[str, Any]:
    qualified = diagnostics.get("qualified", {})
    new_passed: list[str] = qualified.get("passed", [])
    dir_map: dict[str, int] = qualified.get("direction_map", {})

    v1_factors = list(admission.get("passed", []))
    if not new_passed:
        return {
            "status": "skipped",
            "reason": "没有新因子通过体检——「没有足够的新信息」本身就是结论，V2 任务显式跳过",
            "v1_factors": v1_factors,
            "qualified_new": [],
        }

    # 旧因子恒定 +1（P4 已定的方向先验），新因子用诊断矩阵在 IS 段定出的方向
    v2_dirs = {**{f: 1 for f in v1_factors}, **{f: int(dir_map[f]) for f in new_passed}}
    # 只保留面板里真实存在的列
    v2_dirs = {k: v for k, v in v2_dirs.items() if k in panel.columns}

    # 可用性守卫：OOS 段覆盖不足的因子不能入 V2，否则 V2 在 OOS 无法评估
    cov = oos_coverage(panel, list(v2_dirs))
    dropped = {f: round(c, 4) for f, c in cov.items() if c < MIN_OOS_COVERAGE}
    v2_dirs = {f: d for f, d in v2_dirs.items() if f not in dropped}
    if not v2_dirs:
        return {
            "status": "skipped",
            "reason": "所有候选因子在 OOS 段覆盖率都不足，V2 无法评估",
            "dropped_low_coverage": dropped,
        }

    v2_meta = build_composite_v2(panel, v2_dirs, persist=persist)
    if v2_meta.get("status") != "ok":
        return {"status": "v2_failed", "detail": v2_meta}

    v1_ctx = BtContext.build(with_etf=False, composite_dataset="composite")
    v2_ctx = BtContext.build(with_etf=False, composite_dataset=V2_DATASET)
    cmp_meta = compare(v1_ctx, v2_ctx, v1_factors=v1_factors, v2_dirs=v2_dirs, persist=persist)
    cmp_meta["v2"] = v2_meta
    cmp_meta["v1_factors"] = v1_factors
    cmp_meta["v2_dirs"] = v2_dirs
    cmp_meta["dropped_low_coverage"] = dropped
    cmp_meta["oos_coverage"] = {k: round(v, 4) for k, v in cov.items()}
    return cmp_meta
