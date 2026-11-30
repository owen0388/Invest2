"""P3 信号稳定性（Layer 4：``findings/signal_stability`` 与 ``findings/signal_correlation``）。

两件事：

1. **子区间稳定性**：把 signal_stats 里 2020-2022 / 2023-2026 两段的 events 胜率并排放，
   算差值（百分点）。差 > 10pp 即标记 unstable——这是「信号可能只是某一段行情的产物」的
   客观提示，不是结论。
2. **信号相关性矩阵**：同一口径下 14 个信号（0/1 指示序列）的两两 Pearson 相关（等价于
   phi 系数）。目的是让 P4 别把「新高占比高档」和「20 日动量高档」当成两个独立因子——
   它们可能高度同源。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition
from .signals import SIGNALS, build_signal_panel

logger = get_logger(__name__)

STABILITY_DATASET = "signal_stability"
CORRELATION_DATASET = "signal_correlation"
P1 = "2020-2022"
P2 = "2023-2026"
UNSTABLE_PP = 10.0


def compute_stability(stats: pd.DataFrame | None = None, *, persist: bool = True) -> dict[str, Any]:
    if stats is None:
        stats = read_dataset("signal_stats", "findings")
    if stats.empty:
        return {"status": "no_signal_stats"}

    events = stats[(stats["sample_scope"] == "events")].copy()
    if events.empty:
        return {"status": "no_event_rows"}

    keys = ["signal_id", "signal_label", "signal_family", "caliber", "board_id", "benchmark", "horizon"]
    # 一次 pivot 同时取胜率与样本数，避免两次 pivot 行集不一致
    piv = events.pivot_table(
        index=keys, columns="period", values=["win_rate", "n_samples"], aggfunc="first"
    )
    piv = piv.reindex(
        columns=pd.MultiIndex.from_product([["win_rate", "n_samples"], [P1, P2]])
    )

    # 多级列名先拍平，再 reset_index（否则 reset 后列名是混合类型，选不中键列）
    piv.columns = [f"{metric}__{period}" for metric, period in piv.columns]
    out = piv.reset_index()
    out["win_rate_p1"] = out.pop(f"win_rate__{P1}")
    out["win_rate_p2"] = out.pop(f"win_rate__{P2}")
    out["n_p1"] = out.pop(f"n_samples__{P1}").fillna(0).astype(int)
    out["n_p2"] = out.pop(f"n_samples__{P2}").fillna(0).astype(int)
    out["win_rate_diff_pp"] = (out["win_rate_p1"] - out["win_rate_p2"]) * 100.0
    out["insufficient_p1"] = out["n_p1"] < 30
    out["insufficient_p2"] = out["n_p2"] < 30
    out["unstable"] = out["win_rate_diff_pp"].abs() > UNSTABLE_PP
    out["unstable_pp_threshold"] = UNSTABLE_PP
    out["eligible"] = (~out["insufficient_p1"]) & (~out["insufficient_p2"])
    out["fetched_at"] = now_utc_iso()
    out["year"] = 2026  # 结论表按「统计截止年」归档

    if persist:
        cols = keys + ["win_rate_p1", "win_rate_p2", "win_rate_diff_pp", "n_p1", "n_p2",
                       "insufficient_p1", "insufficient_p2", "unstable", "unstable_pp_threshold",
                       "eligible", "fetched_at", "year"]
        upsert_year_partition(
            out[cols], "findings", STABILITY_DATASET, pk=tuple(keys), source="p3.stability"
        )

    eligible = out[out["eligible"]]
    unstable = eligible[eligible["unstable"]]
    return {
        "status": "ok",
        "rows": int(len(out)),
        "eligible_pairs": int(len(eligible)),
        "unstable_pairs": int(len(unstable)),
        "unstable_threshold_pp": UNSTABLE_PP,
        "max_abs_diff_pp": round(float(eligible["win_rate_diff_pp"].abs().max()), 2) if len(eligible) else None,
        "unstable_signal_ids": sorted(unstable["signal_id"].unique().tolist()),
    }


def compute_signal_correlation(panel: pd.DataFrame | None = None, *, persist: bool = True) -> dict[str, Any]:
    if panel is None:
        panel, meta = build_signal_panel()
        if panel.empty:
            return {"status": meta.get("status", "empty_panel")}

    rows: list[dict[str, Any]] = []
    fetched_at = now_utc_iso()
    for caliber, sub in panel.groupby("caliber", observed=True):
        cols = {spec.signal_id: sub[spec.column].astype(float).to_numpy() for spec in SIGNALS}
        ids = list(cols)
        matrix = np.column_stack([cols[i] for i in ids])
        corr = np.corrcoef(matrix, rowvar=False)
        for i, a in enumerate(ids):
            for j, b in enumerate(ids):
                if j < i:
                    continue
                rows.append(
                    {
                        "caliber": caliber,
                        "signal_a": a,
                        "signal_b": b,
                        "corr": float(corr[i, j]) if not np.isnan(corr[i, j]) else np.nan,
                        "n_obs": int(len(sub)),
                        "fetched_at": fetched_at,
                        "year": 2026,
                    }
                )

    out = pd.DataFrame(rows)
    if persist and not out.empty:
        upsert_year_partition(
            out, "findings", CORRELATION_DATASET, pk=("caliber", "signal_a", "signal_b"), source="p3.correlation"
        )

    upper = out[(out["signal_a"] != out["signal_b"])]
    top = upper.reindex(upper["corr"].abs().sort_values(ascending=False).index).head(3)
    return {
        "status": "ok",
        "rows": int(len(out)),
        "calibers": sorted(out["caliber"].unique().tolist()) if not out.empty else [],
        "max_abs_offdiag_corr": round(float(upper["corr"].abs().max()), 4) if not upper.empty else None,
        "top_pairs": [
            {"a": r.signal_a, "b": r.signal_b, "corr": round(float(r.corr), 4), "caliber": r.caliber}
            for r in top.itertuples(index=False)
        ],
    }
