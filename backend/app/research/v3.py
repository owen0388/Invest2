"""P6 第三版复合（V3）与对照回测（Layer 5：``data/findings/composite_v3`` / ``p6_backtest_v3``）。

只在**有新因子通过升级版四门禁**时才执行（否则显式跳过，「没有足够的新信息」即是结论）。

V3 因子池
---------
* 通过升级版门禁的**新**基本面景气因子；
* 通过**同一套**门禁的旧强度因子。

若旧因子一个都没过门（P6 实测就是这种情况），V3 就是单因子复合——这是数据决定的，
不为了「看起来像多因子」而把没过门的旧因子塞回去。

规则一处不改
------------
正交化（逐日横截面 Gram-Schmidt）、rank 等权、三轨定义、成本三档、ETF as-of、
随机 1000 次，全部沿用 P4/P5。差异清单由 ``composite_v2.rule_diff`` 现场比对。

BURNED_OOS 纪律
---------------
2024-07-01 之后的每一行输出都带 ``oos_label = "BURNED_OOS"``，
严禁当作干净样本外。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition
from .backtest import BASE_COST, COST_LEVELS, SEGMENTS, TRACKS, BtContext, _metrics, simulate
from .composite_v2 import build_composite_v2, rule_diff, UNCHANGED_RULES, oos_coverage
from .p6_diag import NEW_FACTORS, OLD_FACTORS
from .splits import OOS_START, RANDOM_PERCENTILE, RANDOM_SEED_COUNT, walk_forward_windows
from .turnover_diag import simulate_group
from .validation import random_distribution

logger = get_logger(__name__)

V3_DATASET = "composite_v3"
BT_DATASET = "p6_backtest_v3"

SEGMENTS_P6 = (("IS", "IS"), ("BURNED_OOS", "OOS"))
BENCH = "000300"


def _seg_label(key: str) -> str:
    return "BURNED_OOS" if key == "OOS" else key


def run_v3(
    *,
    panel: pd.DataFrame,
    gate: dict[str, Any],
    persist: bool = True,
    seeds: int = RANDOM_SEED_COUNT,
    buffer_enabled: bool = True,
) -> dict[str, Any]:
    """``gate`` 为 ``compute_p6_diagnostics`` 的 ``qualified`` 结果。"""
    qualified = gate or {}
    new_passed: list[str] = list(qualified.get("passed") or [])
    dir_map: dict[str, int] = dict(qualified.get("direction_map") or {})

    if not new_passed:
        return {
            "status": "skipped",
            "reason": "没有任何新因子通过升级版四门禁——按指令显式跳过 V3，不降门槛凑数",
            "new_passed": [],
        }

    # 旧因子必须过**同一套**门禁才算数；P6 实测没有一个过门，这里如实反映
    old_passed = [f for f in OLD_FACTORS if qualified.get("old_passed") and f in qualified["old_passed"]]

    v3_dirs: dict[str, int] = {f: int(dir_map[f]) for f in new_passed}
    for f in old_passed:
        v3_dirs[f] = int((qualified.get("old_direction_map") or {}).get(f, 1))
    v3_dirs = {k: v for k, v in v3_dirs.items() if k in panel.columns}

    v1_factors = list((qualified.get("v1_factors") or []) or []) or ["q_ret20", "q_ret60", "q_up", "q_nh20"]

    v3_meta = build_composite_v2(
        panel, v3_dirs, persist=persist, dataset=V3_DATASET, source="p6.composite_v3"
    )
    if v3_meta.get("status") != "ok":
        return {"status": "v3_failed", "detail": v3_meta}

    v1_ctx = BtContext.build(with_etf=False, composite_dataset="composite")
    v3_ctx = BtContext.build(with_etf=False, composite_dataset=V3_DATASET)

    rows: list[dict] = []
    wf_rows: list[dict] = []
    fetched_at = now_utc_iso()

    for track in TRACKS:
        for freq in ("W", "M"):
            for seg_label, seg_key in SEGMENTS_P6:
                outs = {
                    "V1": simulate(v1_ctx, track, freq, variant="composite", segment=seg_key, cost=BASE_COST),
                    "V3": simulate(v3_ctx, track, freq, variant="composite", segment=seg_key, cost=BASE_COST),
                    "等权": simulate(v1_ctx, track, freq, variant="equal", segment=seg_key, cost=BASE_COST),
                }
                if not outs["V3"].get("metrics"):
                    continue
                rnd = random_distribution(v1_ctx, track, freq, seg_key, seeds=seeds)
                for name, out in outs.items():
                    m = out.get("metrics") or {}
                    if not m:
                        continue
                    rows.append({
                        "track": track, "freq": freq, "segment": seg_label,
                        "oos_label": "BURNED_OOS" if seg_label == "BURNED_OOS" else "",
                        "variant": name,
                        "periods": m.get("periods"),
                        "ann_return": m.get("ann_return"),
                        "excess_ann_000300": m.get("excess_ann_000300"),
                        "excess_ann_000985": m.get("excess_ann_000985"),
                        "sharpe": m.get("sharpe"),
                        "max_drawdown": m.get("max_drawdown"),
                        "avg_turnover": m.get("avg_turnover"),
                        "random_p99_2": rnd.get("excess_p99_2"),
                        "fetched_at": fetched_at,
                        "year": 2026,
                    })

                # 成本敏感性（V3 三档，沿用 P4 的档位，不新增）
                for cost in COST_LEVELS:
                    out = simulate(v3_ctx, track, freq, variant="composite", segment=seg_key, cost=cost)
                    m = out.get("metrics") or {}
                    if not m:
                        continue
                    rows.append({
                        "track": track, "freq": freq, "segment": seg_label,
                        "oos_label": "BURNED_OOS" if seg_label == "BURNED_OOS" else "",
                        "variant": f"V3@cost{cost}",
                        "periods": m.get("periods"),
                        "ann_return": m.get("ann_return"),
                        "excess_ann_000300": m.get("excess_ann_000300"),
                        "avg_turnover": m.get("avg_turnover"),
                        "fetched_at": fetched_at, "year": 2026,
                    })

            # V3 + 缓冲区：只在 A 轨、周频上呈现——缓冲区规则（Top2 进/Top5 出）
            # 是在 A 轨（10 选 3）上验证的，外推到 B/C 轨属于未经证据的延伸
            if buffer_enabled and track == "A":
                for seg_label, seg_key in SEGMENTS_P6:
                    out = simulate_group(
                        v3_ctx, freq="W1", buffer=True, segment=seg_key, cost=BASE_COST,
                        track=track,
                    )
                    m = out.get("metrics") or {}
                    if not m:
                        continue
                    rows.append({
                        "track": track, "freq": "W", "segment": seg_label,
                        "oos_label": "BURNED_OOS" if seg_label == "BURNED_OOS" else "",
                        "variant": "V3+buffer",
                        "periods": m.get("periods"),
                        "ann_return": m.get("ann_return"),
                        "excess_ann_000300": m.get("excess_ann_000300"),
                        "excess_ann_000985": m.get("excess_ann_000985"),
                        "sharpe": m.get("sharpe"),
                        "max_drawdown": m.get("max_drawdown"),
                        "avg_turnover": m.get("avg_turnover"),
                        "fetched_at": fetched_at, "year": 2026,
                    })

    # ---- IS Walk-Forward（只跑 IS 内的窗，逐窗超额）----
    windows = [w for w in walk_forward_windows(v1_ctx.dates) if not w.oos]
    for track in ("A",):
        for freq in ("W", "M"):
            for name, ctx in (("V1", v1_ctx), ("V3", v3_ctx)):
                out = simulate(ctx, track, freq, variant="composite", segment="IS", cost=BASE_COST)
                periods = pd.DataFrame(out.get("periods") or [])
                if periods.empty:
                    continue
                periods["bench"] = periods["next_date"].map(
                    lambda d: 0.0
                )
                # 用基准序列重建逐期基准收益
                bench = ctx.bench[BENCH]
                periods["bench_ret"] = [
                    float(bench.get(b) / bench.get(a) - 1.0)
                    if bench.get(a) and bench.get(b) else 0.0
                    for a, b in zip(periods["rebalance_date"], periods["next_date"])
                ]
                for w in windows:
                    sub = periods[(periods["next_date"] >= w.hold_start) & (periods["next_date"] <= w.hold_end)]
                    if sub.empty:
                        continue
                    pr = float(np.prod(1.0 + sub["net_return"].to_numpy()) - 1.0)
                    br = float(np.prod(1.0 + sub["bench_ret"].to_numpy()) - 1.0)
                    wf_rows.append({
                        "track": track, "freq": freq, "variant": name, "window": w.index,
                        "hold_start": w.hold_start, "hold_end": w.hold_end,
                        "port_return": round(pr, 6), "bench_return": round(br, 6),
                        "excess_vs_bench": round(pr - br, 6),
                        "oos_label": "", "fetched_at": fetched_at, "year": 2026,
                    })

    df = pd.DataFrame(rows)
    if df.empty:
        return {"status": "no_rows"}

    if persist:
        replace_year_partition(
            df, "findings", BT_DATASET,
            pk=("track", "freq", "segment", "variant"), source="p6.v3",
        )
        if wf_rows:
            replace_year_partition(
                pd.DataFrame(wf_rows), "findings", "p6_backtest_v3_wf",
                pk=("track", "freq", "variant", "window"), source="p6.v3",
            )

    # ---- 汇总判定 ----
    cmp = df[df["variant"].isin(["V1", "V3", "等权"])].pivot_table(
        index=["track", "freq", "segment"], columns="variant", values="excess_ann_000300"
    ).reset_index()
    rnd_map = df[df["variant"] == "V3"][["track", "freq", "segment", "random_p99_2"]]
    cmp = cmp.merge(rnd_map, on=["track", "freq", "segment"], how="left")
    cmp["v3_beat_v1"] = cmp["V3"] > cmp["V1"]
    cmp["v3_beat_equal"] = cmp["V3"] > cmp["等权"]
    cmp["v3_beat_random"] = cmp["V3"] > cmp["random_p99_2"]

    wf = pd.DataFrame(wf_rows)
    wf_summary = {}
    if not wf.empty:
        # 必须按 (版本, 频率) 分别汇总：周频与月频的窗口收益不可混在一起平均，
        # 否则「窗口数」会翻倍成 20，看着像把 BURNED_OOS 窗也算进来了
        wf["key"] = wf["variant"] + "/" + wf["freq"]
        for key, sub in wf.groupby("key"):
            wf_summary[key] = {
                "windows": int(sub["window"].nunique()),
                "freq": str(sub["freq"].iloc[0]),
                "is_only": True,
                "mean_excess": round(float(sub["excess_vs_bench"].mean()), 5),
                "win_rate": round(float((sub["excess_vs_bench"] > 0).mean()), 4),
            }

    coverage = oos_coverage(panel, list(v3_dirs))
    return {
        "status": "ok",
        "v3_dirs": v3_dirs,
        "v3": v3_meta,
        "old_passed": old_passed,
        "rows": len(df),
        "summary": cmp.to_dict("records"),
        "v3_beat_v1": int(cmp["v3_beat_v1"].sum()),
        "v3_beat_equal": int(cmp["v3_beat_equal"].sum()),
        "v3_beat_random": int(cmp["v3_beat_random"].sum()),
        "n_combos": int(len(cmp)),
        "wf": wf_summary,
        "wf_windows": len(windows),
        "wf_is_only": True,
        "rule_diff": rule_diff(v1_factors, v3_dirs, version="V3"),
        "unchanged_rules": UNCHANGED_RULES,
        "oos_coverage": {k: round(v, 4) for k, v in coverage.items()},
        "seeds": seeds,
        "buffer_enabled": bool(buffer_enabled),
    }
