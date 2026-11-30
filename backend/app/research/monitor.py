"""双口径差异监控（Layer 3：``data/research/caliber_diff``）。

P3 指令第 2 节第 3 条（修订版）已钉死口径：

    指标 = 两套口径「各自全板块每日均值 up_ratio」之差
           diff = mean(up_ratio | csi_exact, 当日全部板块)
                - mean(up_ratio | sw_upper_bound, 当日全部板块)

**不做板块级一一映射**（申万 31 个行业与中证 10 个行业本来就不是一一对应，硬配会引入
配对误差）。差值绝对值 > 5pp 且连续 5 个交易日即告警，含义是申万上界偏差在恶化。

为什么要监控：``sw_upper_bound`` 用 ``in_date`` 单端过滤，拿不到 ``out_date``，成员只能
偏多。若「多算的成员」随时间变多，申万口径的上涨占比会系统性偏离中证口径，此时任何跨
口径结论都不能直接下。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition

logger = get_logger(__name__)

DATASET = "caliber_diff"
THRESHOLD_PP = 5.0   # 差值绝对值阈值（百分点）
PERSIST_DAYS = 5     # 连续超阈值天数


def compute_caliber_diff(
    start: str = "2020-01-02", end: str | None = None, *, persist: bool = True
) -> dict[str, Any]:
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")
    if breadth.empty:
        return {"status": "no_breadth"}
    breadth = breadth[breadth["trade_date"] >= start]
    if end:
        breadth = breadth[breadth["trade_date"] <= end]
    breadth = breadth[pd.to_numeric(breadth["valid_member_count"], errors="coerce").fillna(0) > 0]
    if breadth.empty:
        return {"status": "no_valid_rows"}

    # 每日 × 口径的板块均值（等权，不按成分数加权；口径内部板板等权才是「全板块均值」）
    daily = (
        breadth.groupby(["trade_date", "caliber"], observed=True)["up_ratio"]
        .mean()
        .unstack("caliber")
        .sort_index()
    )
    for col in ("csi_exact", "sw_upper_bound"):
        if col not in daily.columns:
            return {"status": f"missing_caliber:{col}"}
    daily = daily.dropna(subset=["csi_exact", "sw_upper_bound"])
    if daily.empty:
        return {"status": "no_overlap_dates"}

    out = pd.DataFrame(
        {
            "trade_date": daily.index.astype(str),
            "csi_mean_up_ratio": daily["csi_exact"].to_numpy(dtype=float),
            "sw_mean_up_ratio": daily["sw_upper_bound"].to_numpy(dtype=float),
        }
    )
    out["diff_pp"] = (out["csi_mean_up_ratio"] - out["sw_mean_up_ratio"]) * 100.0
    out["abs_diff_pp"] = out["diff_pp"].abs()
    over = (out["abs_diff_pp"] > THRESHOLD_PP).to_numpy()

    # 连续超阈值计数：满足则 +1，否则清零
    streak = np.zeros(len(out), dtype=int)
    run = 0
    for i, flag in enumerate(over):
        run = run + 1 if flag else 0
        streak[i] = run
    out["over_streak"] = streak
    out["alert"] = streak >= PERSIST_DAYS

    # 告警窗口：把连续 alert 段合并成 (start, end, peak_pp)
    windows: list[dict[str, Any]] = []
    if out["alert"].any():
        current: dict[str, Any] | None = None
        for row in out[out["over_streak"] > 0].itertuples(index=False):
            if row.over_streak == 1:
                if current:
                    windows.append(current)
                current = {"start": row.trade_date, "end": row.trade_date, "peak_pp": row.abs_diff_pp,
                           "alerted": False}
            if current is not None:
                current["end"] = row.trade_date
                current["peak_pp"] = max(current["peak_pp"], row.abs_diff_pp)
                current["alerted"] = current["alerted"] or bool(row.alert)
        if current:
            windows.append(current)

    out["caliber_pair"] = "csi_exact - sw_upper_bound"
    out["threshold_pp"] = THRESHOLD_PP
    out["persist_days"] = PERSIST_DAYS
    out["source"] = "p3.caliber_diff"
    out["fetched_at"] = now_utc_iso()
    out["year"] = out["trade_date"].str[:4].astype(int)

    if persist:
        cols = [
            "trade_date", "caliber_pair", "csi_mean_up_ratio", "sw_mean_up_ratio", "diff_pp",
            "abs_diff_pp", "over_streak", "alert", "threshold_pp", "persist_days", "source",
            "fetched_at", "year",
        ]
        for year, chunk in out[cols].groupby("year"):
            upsert_year_partition(chunk, "research", DATASET, pk=("trade_date",), source="p3.caliber_diff")

    peak = out.loc[out["abs_diff_pp"].idxmax()]
    return {
        "status": "ok",
        "rows": int(len(out)),
        "dates": int(out["trade_date"].nunique()),
        "first_date": str(out["trade_date"].min()),
        "last_date": str(out["trade_date"].max()),
        "threshold_pp": THRESHOLD_PP,
        "persist_days": PERSIST_DAYS,
        "max_abs_diff_pp": round(float(peak["abs_diff_pp"]), 3),
        "max_diff_date": str(peak["trade_date"]),
        "max_diff_signed_pp": round(float(peak["diff_pp"]), 3),
        "mean_abs_diff_pp": round(float(out["abs_diff_pp"].mean()), 3),
        "over_threshold_days": int(over.sum()),
        "alert_days": int(out["alert"].sum()),
        "alert_windows": [w for w in windows if w["alerted"]],
        "all_windows": windows,
        "trade_dates": int(len(out)),
    }
