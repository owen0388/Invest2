"""P3 信号统计（Layer 4：``data/findings/signal_stats``）。

统计口径（P3 指令第 4 节已拍板，不得改动）：

* 评价指标 = 触发后 5/10/20/60 日**板块超额收益**，相对 ``000300.SH`` 与 ``000985.CSI``
  分别统计、**不取平均**；
* 分档 = 过去 250 日分位的 20% / 80%，中间区间不触发；
* 样本双口径：``active_days`` 为全部满足信号的交易日；``events`` 为状态由 False→True 的
  首次触发日（连续触发与冷却期内的重复日不计为新事件）。**样本不足（< 30）以 events 为准**；
* 单板块 events < 30 时，额外给 ``pooled_events``（按 caliber 合并全板块），且必须显式
  标注 pooled，禁止与单板块结果混读；
* 尾部截断：窗口不满的触发日其未来收益为 NaN，直接剔除，不做局部收益替代。

本模块只产出分布统计（样本数 / 均值 / 中位数 / 分位 / 胜率），
**不含任何评分、排名、推荐语义**。
"""

from __future__ import annotations

from typing import Any, Iterable

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import upsert_year_partition
from .signals import HORIZONS, SIGNALS, build_signal_panel

logger = get_logger(__name__)

DATASET = "signal_stats"
MIN_EVENTS = 30

PERIODS: dict[str, tuple[str, str]] = {
    "full": ("2020-01-02", "2099-12-31"),
    "2020-2022": ("2020-01-02", "2022-12-31"),
    "2023-2026": ("2023-01-01", "2099-12-31"),
}
PERIOD_LABELS = tuple(PERIODS)

BENCH_TAGS = ("000300", "000985")


def _stats(values: np.ndarray) -> dict[str, Any]:
    clean = values[~np.isnan(values)]
    n = int(clean.size)
    if n == 0:
        return {"n_samples": 0, "mean_excess": np.nan, "median_excess": np.nan,
                "p10": np.nan, "p25": np.nan, "p75": np.nan, "p90": np.nan,
                "std_excess": np.nan, "win_rate": np.nan}
    return {
        "n_samples": n,
        "mean_excess": float(clean.mean()),
        "median_excess": float(np.median(clean)),
        "p10": float(np.percentile(clean, 10)),
        "p25": float(np.percentile(clean, 25)),
        "p75": float(np.percentile(clean, 75)),
        "p90": float(np.percentile(clean, 90)),
        "std_excess": float(clean.std(ddof=1)) if n > 1 else np.nan,
        "win_rate": float((clean > 0).mean()),
    }


def _event_mask(signal: pd.Series) -> pd.Series:
    """False→True 的首次触发日；状态持续的连续日为 False。"""
    prev = signal.shift(1).fillna(False).astype(bool)
    return signal & ~prev


def compute_signal_stats(
    panel: pd.DataFrame | None = None, *, persist: bool = True, periods: Iterable[str] = PERIOD_LABELS
) -> dict[str, Any]:
    if panel is None:
        panel, meta = build_signal_panel()
        if panel.empty:
            return {"status": meta.get("status", "empty_panel")}
    panel = panel.sort_values(["board_id", "trade_date"]).reset_index(drop=True)
    dates = panel["trade_date"].to_numpy()

    # 事件掩码：直接落成面板列（按板块分组做 False→True 上升沿），后续按期间切分
    for spec in SIGNALS:
        panel[f"ev_{spec.signal_id}"] = (
            panel.groupby("board_id", observed=True)[spec.column]
            .transform(_event_mask)
            .fillna(False)
            .astype(bool)
        )

    board_meta = (
        panel.groupby("board_id", observed=True)
        .agg(caliber=("caliber", "first"), board_name=("name", "first"), level=("level", "first"))
        .to_dict("index")
    )

    rows: list[dict[str, Any]] = []
    fetched_at = now_utc_iso()

    for spec in SIGNALS:
        flag = panel[spec.column].to_numpy()
        # 逐板块 × 基准 × 窗口 × 期间 × 样本口径
        for board_id, sub in panel.groupby("board_id", observed=True):
            idx = sub.index.to_numpy()
            sub_dates = dates[idx]
            events = panel[f"ev_{spec.signal_id}"].to_numpy()[idx]
            meta = board_meta[board_id]
            for tag in BENCH_TAGS:
                for horizon in HORIZONS:
                    col = f"excess_{tag}_{horizon}"
                    if col not in panel.columns:
                        continue
                    values = panel[col].to_numpy()[idx]
                    f = flag[idx]
                    e = events
                    for period in periods:
                        lo, hi = PERIODS[period]
                        in_period = (sub_dates >= lo) & (sub_dates <= hi)
                        if not in_period.any():
                            continue
                        base = {"signal_id": spec.signal_id, "signal_label": spec.label,
                                "signal_family": spec.family, "caliber": meta["caliber"],
                                "board_id": board_id, "board_name": meta["board_name"],
                                "level": meta["level"], "benchmark": tag, "horizon": horizon,
                                "period": period, "sample_kind": "board",
                                "stat_start": str(sub_dates[in_period].min()),
                                "stat_end": str(sub_dates[in_period].max()),
                                "fetched_at": fetched_at}
                        for kind, mask in (
                            ("events", in_period & e),
                            ("active_days", in_period & f),
                            ("baseline_days", in_period & ~f),
                        ):
                            row = dict(base)
                            row["sample_scope"] = kind
                            row.update(_stats(values[mask]))
                            row["insufficient_sample"] = bool(kind == "events" and row["n_samples"] < MIN_EVENTS)
                            rows.append(row)

    board_df = pd.DataFrame(rows)

    # ---- pooled：按 caliber 合并全板块（必须显式标注，不得冒充单板块结论）----
    pooled_rows: list[dict[str, Any]] = []
    for spec in SIGNALS:
        flag = panel[spec.column].to_numpy()
        for caliber, cal_sub in panel.groupby("caliber", observed=True):
            idx = cal_sub.index.to_numpy()
            sub_dates = dates[idx]
            events_all = panel[f"ev_{spec.signal_id}"].to_numpy()[idx]
            for tag in BENCH_TAGS:
                for horizon in HORIZONS:
                    col = f"excess_{tag}_{horizon}"
                    if col not in panel.columns:
                        continue
                    values = panel[col].to_numpy()[idx]
                    f = flag[idx]
                    e = events_all  # 已按 idx 取过子集，不能再索引一次
                    for period in periods:
                        lo, hi = PERIODS[period]
                        in_period = (sub_dates >= lo) & (sub_dates <= hi)
                        if not in_period.any():
                            continue
                        base = {"signal_id": spec.signal_id, "signal_label": spec.label,
                                "signal_family": spec.family, "caliber": caliber,
                                "board_id": f"pooled:{caliber}", "board_name": f"{caliber} 全板块池",
                                "level": "pooled", "benchmark": tag, "horizon": horizon,
                                "period": period, "sample_kind": "pooled",
                                "stat_start": str(sub_dates[in_period].min()),
                                "stat_end": str(sub_dates[in_period].max()),
                                "fetched_at": fetched_at}
                        for kind, mask in (("pooled_events", in_period & e), ("pooled_active_days", in_period & f)):
                            row = dict(base)
                            row["sample_scope"] = kind
                            row.update(_stats(values[mask]))
                            # 只有 events 口径才做样本量标注（active_days 天然更多，不参与判定）
                            row["insufficient_sample"] = bool(
                                kind == "pooled_events" and row["n_samples"] < MIN_EVENTS
                            )
                            pooled_rows.append(row)

    out = pd.concat([board_df, pd.DataFrame(pooled_rows)], ignore_index=True)
    out = out.sort_values(["signal_id", "caliber", "board_id", "benchmark", "horizon", "period", "sample_scope"])
    out["year"] = out["stat_end"].str[:4].astype(int)

    if persist:
        cols = [
            "signal_id", "signal_label", "signal_family", "caliber", "board_id", "board_name",
            "level", "sample_kind", "sample_scope", "benchmark", "horizon", "period",
            "n_samples", "mean_excess", "median_excess", "p10", "p25", "p75", "p90",
            "std_excess", "win_rate", "insufficient_sample", "stat_start", "stat_end",
            "fetched_at", "year",
        ]
        for year, chunk in out[cols].groupby("year"):
            upsert_year_partition(
                chunk, "findings", DATASET,
                pk=("signal_id", "caliber", "board_id", "benchmark", "horizon", "period", "sample_scope"),
                source="p3.signal_stats",
            )

    events_only = out[(out["sample_scope"] == "events") & (out["period"] == "full")]
    return {
        "status": "ok",
        "rows": int(len(out)),
        "boards": int(out[out["sample_kind"] == "board"]["board_id"].nunique()),
        "signals": int(out["signal_id"].nunique()),
        "fetched_at": fetched_at,
        "min_events": int(events_only["n_samples"].min()) if not events_only.empty else 0,
        "median_events": float(events_only["n_samples"].median()) if not events_only.empty else 0.0,
        "insufficient_board_signal_pairs": int(events_only["insufficient_sample"].sum()),
        "stat_start": str(out["stat_start"].min()),
        "stat_end": str(out["stat_end"].max()),
    }
