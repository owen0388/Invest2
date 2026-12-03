"""P4 复合信号：pooled 准入 → 连续因子正交化 → 统计合成（Layer 5：``data/findings/composite/``）。

三条不许动的口径（P4 指令第 4 节）：

1. **准入在 pooled 层判定**：用 P3 的 ``pooled_events`` 统计（csi_exact 全板块聚合池），
   要求两子区间 events 均 ≥ 30 且 |胜率差| ≤ 10pp。单板块数据只作参考，不参与判定
   （P3 实测单板块拆段平均仅 ~16 次，按单板块过门会把趋势信号误筛掉）。
   若无任何因子过门 → 返回 ``no_signal_passed``，调用方必须显式停止，禁止降阈硬凑。
2. **准入与合成都用连续分位因子**：``q_ret20 / q_ret60 / q_up / q_nh20 / q_a60``，
   不用 0/1 信号排名（0/1 会大量并列截断）。
3. **正交化只用统计法**：**逐日横截面 Gram-Schmidt**。系数来自当日横截面（同日 20 个板块），
   不含任何未来数据；不对收益做任何回归拟合，也不引入机器学习。

方向约定：五个因子都是「强度/参与度」类指标，**方向先验固定为正向**（分位越高越好）。
P3 实测「低档」变体在 2023-2026 段的 pooled 均值普遍 ≈ 0 或为负，没有可用的反转证据，
因此不做「用样本挑方向」这种事后拟合。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition

logger = get_logger(__name__)

DATASET = "composite"
MIN_EVENTS = 30
MAX_WIN_DIFF_PP = 10.0

# 因子 -> 用于准入判定的 P3 信号（正向 = 高档）
FACTORS: dict[str, dict[str, str]] = {
    "q_ret20": {"column": "q_ret20", "signal": "trend_ret20_high", "label": "20 日动量分位"},
    "q_ret60": {"column": "q_ret60", "signal": "trend_ret60_high", "label": "60 日动量分位"},
    "q_up": {"column": "q_up", "signal": "breadth_up_high", "label": "上涨占比分位"},
    "q_nh20": {"column": "q_nh20", "signal": "breadth_nh20_high", "label": "20 日新高占比分位"},
    "q_a60": {"column": "q_a60", "signal": "breadth_a60_high", "label": "站上 60 日线占比分位"},
}


# ------------------------------------------------------------------ 准入
def evaluate_admission(
    stats: pd.DataFrame,
    *,
    benchmark: str = "000300",
    horizon: int = 20,
    periods: tuple[str, str] = ("2020-2022", "2023-2026"),
) -> dict[str, Any]:
    """pooled 层准入判定。返回逐因子结论与是否整体停止。

    ``periods`` 是「两段一致性」检查用的窗口，默认 ``("2020-2022", "2023-2026")``。

    .. warning::
       默认第二段 ``2023-2026`` **覆盖了 OOS 区间（2024-07 起）**：因子集是拿含 OOS 的
       全样本筛出来的，再拿去做 OOS 验证，因此那段 OOS 必须标注 ``BURNED_OOS``，
       不能当作干净样本外。这不是 bug 而是历史口径（预注册已锁定，改它会改变 P4 因子集）。

       若要产出**干净样本外**，调用时传 ``periods=("2020-2022", "2023-2024H1")``
       之类的切法，并重新跑 P4/P5——属于口径变更，必须单独发起，不得在 bug 修复里顺手改。
    """
    if stats.empty:
        return {"status": "no_stats", "factors": [], "passed": [], "stop": True}

    pooled = stats[
        (stats["sample_scope"] == "pooled_events")
        & (stats["caliber"] == "csi_exact")
        & (stats["benchmark"] == benchmark)
        & (stats["horizon"] == horizon)
    ]
    if pooled.empty:
        return {"status": "no_pooled_rows", "factors": [], "passed": [], "stop": True}

    p1, p2 = periods
    rows: list[dict[str, Any]] = []
    for factor, spec in FACTORS.items():
        sub = pooled[pooled["signal_id"] == spec["signal"]]
        if sub.empty:
            rows.append({"factor": factor, "label": spec["label"], "signal": spec["signal"],
                         "passed": False, "reason": "缺少 pooled 统计"})
            continue
        by_period = sub.set_index("period")
        n1 = int(by_period["n_samples"].get(p1, 0) or 0)
        n2 = int(by_period["n_samples"].get(p2, 0) or 0)
        w1 = by_period["win_rate"].get(p1, np.nan)
        w2 = by_period["win_rate"].get(p2, np.nan)
        diff = (float(w1) - float(w2)) * 100.0 if pd.notna(w1) and pd.notna(w2) else np.nan
        m1 = float(by_period["mean_excess"].get(p1, np.nan))
        m2 = float(by_period["mean_excess"].get(p2, np.nan))

        reasons = []
        if n1 < MIN_EVENTS:
            reasons.append(f"2020-2022 events {n1} < {MIN_EVENTS}")
        if n2 < MIN_EVENTS:
            reasons.append(f"2023-2026 events {n2} < {MIN_EVENTS}")
        if not np.isnan(diff) and abs(diff) > MAX_WIN_DIFF_PP:
            reasons.append(f"两段胜率差 {diff:+.1f}pp 超 {MAX_WIN_DIFF_PP:.0f}pp")
        if np.isnan(diff):
            reasons.append("胜率缺失")
        rows.append(
            {
                "factor": factor,
                "label": spec["label"],
                "signal": spec["signal"],
                "n_p1": n1,
                "n_p2": n2,
                "win_p1": None if pd.isna(w1) else round(float(w1), 4),
                "win_p2": None if pd.isna(w2) else round(float(w2), 4),
                "win_diff_pp": None if np.isnan(diff) else round(diff, 2),
                "mean_p1": None if np.isnan(m1) else round(m1, 5),
                "mean_p2": None if np.isnan(m2) else round(m2, 5),
                "passed": not reasons,
                "reason": "；".join(reasons) if reasons else "两段样本充足且胜率稳定",
            }
        )

    passed = [r["factor"] for r in rows if r["passed"]]
    return {
        "status": "ok",
        "rule": {
            "level": "pooled",
            "caliber": "csi_exact",
            "benchmark": benchmark,
            "horizon": horizon,
            "min_events": MIN_EVENTS,
            "max_win_diff_pp": MAX_WIN_DIFF_PP,
        },
        "factors": rows,
        "passed": passed,
        "stop": not passed,
        "evaluated_at": now_utc_iso(),
    }


# ------------------------------------------------------------------ 正交化
def _orthogonalize_cross_section(matrix: np.ndarray) -> np.ndarray:
    """逐日横截面 Gram-Schmidt：第 k 列对前 k-1 列回归取残差。

    ``matrix`` 形状 (n_boards, n_factors)，返回同形状的残差矩阵（逐列标准化）。
    系数只来自当天的横截面，因此严格 as-of。
    """
    n, k = matrix.shape
    if n < 2:
        return np.full_like(matrix, np.nan)
    out = np.empty_like(matrix)
    for j in range(k):
        col = matrix[:, j]
        mask = ~np.isnan(col)
        if mask.sum() < 2:
            out[:, j] = np.nan
            continue
        resid = col.copy()
        for i in range(j):
            prev = out[:, i]
            pair = mask & ~np.isnan(prev)
            if pair.sum() < 2:
                continue
            x = prev[pair]
            y = resid[pair]
            denom = float(np.dot(x, x))
            if denom <= 1e-12:
                continue
            beta = float(np.dot(x, y)) / denom
            resid = resid - beta * np.nan_to_num(prev)
        out[:, j] = resid
    return out


def _winsorize_mad(matrix: np.ndarray, n_mad: float = 3.5) -> np.ndarray:
    """逐列中位数绝对偏差（MAD）去极值，防止 N=10 窄截面上单点异常值扭曲 z-score。"""
    out = matrix.astype(float, copy=True)
    for j in range(out.shape[1]):
        col = out[:, j]
        valid = np.isfinite(col)
        if valid.sum() < 3:
            continue
        med = float(np.median(col[valid]))
        mad = float(np.median(np.abs(col[valid] - med)))
        scale = 1.4826 * mad
        if scale <= 1e-12:
            continue
        lo, hi = med - n_mad * scale, med + n_mad * scale
        out[valid, j] = np.clip(col[valid], lo, hi)
    return out


def _rank_pct(values: np.ndarray) -> np.ndarray:
    s = pd.Series(values)
    return s.rank(pct=True).to_numpy()


def build_composite(
    panel: pd.DataFrame,
    admission: dict[str, Any],
    *,
    persist: bool = True,
    tolerate_missing: bool = False,
    min_valid_factors: int | None = None,
    winsorize_mad: float | None = None,
) -> dict[str, Any]:
    """用通过准入的连续因子合成复合信号（逐日横截面）。

    * ``tolerate_missing=True``（或指定 ``min_valid_factors``）：保留有效因子数
      ``>= ceil(K/2)`` 的板块，缺失因子在秩合成阶段填中性值 ``0.5``，避免单因子缺数整行丢弃。
    * ``winsorize_mad``：传入阈值（如 ``3.5``）时，在窄截面 z-score 前先做 MAD 去极值。
    """
    factors = admission.get("passed", [])
    if not factors:
        return {"status": "no_signal_passed", "passed": [], "stop": True}

    if panel.empty:
        return {"status": "empty_panel"}

    # 分口径、分层级各自做横截面：csi_exact 是主口径，sw_upper_bound 仅作同口径纵向对照；
    # L1 与 L2 分开正交化，避免 100% 子集关系把 L2 的分数压成 L1 的影子。
    cols = [FACTORS[f]["column"] for f in factors]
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
    grouped_days = df.groupby(["caliber", "level", "trade_date"], observed=True)
    for (_caliber, _level, day), sub in grouped_days:
        sub = sub.sort_values("board_id")
        mat = sub[cols].to_numpy(dtype=float)
        row_valid = np.isfinite(mat).sum(axis=1)
        if winsorize_mad is not None:
            mat = _winsorize_mad(mat, n_mad=float(winsorize_mad))
        # 逐列 z-score（当天横截面），让不同量纲的因子可比
        mu = np.nanmean(mat, axis=0)
        sd = np.nanstd(mat, axis=0)
        sd[~np.isfinite(sd) | (sd < 1e-12)] = 1.0
        z = (mat - mu) / sd

        orth = _orthogonalize_cross_section(z)
        ranks = np.column_stack([_rank_pct(orth[:, j]) for j in range(orth.shape[1])])
        if req < len(cols):
            ranks = np.where(np.isfinite(ranks), ranks, 0.5)
        composite = np.nanmean(ranks, axis=1)

        out = pd.DataFrame(
            {
                "trade_date": day,
                "board_id": sub["board_id"].to_numpy(),
                "caliber": _caliber,
                "level": sub["level"].to_numpy(),
                "board_name": sub["name"].to_numpy(),
                "n_factors": len(cols),
                "valid_factors": row_valid.astype(int),
                "composite": composite,
            }
        )
        out["composite_pct"] = _rank_pct(composite) if len(composite) > 1 else 1.0
        for j, f in enumerate(factors):
            out[f"z_{f}"] = z[:, j]
            out[f"orth_{f}"] = orth[:, j]
            out[f"rank_{f}"] = ranks[:, j]
        frames.append(out)

    result = pd.concat(frames, ignore_index=True)
    result["as_of_basis"] = (
        f"quantile_window=250;min_periods=60;orth=cross_section_gram_schmidt;"
        f"weights=equal({len(factors)});direction=+1"
    )
    result["factors_used"] = ",".join(factors)
    result["source"] = "p4.composite"
    result["fetched_at"] = now_utc_iso()
    result["year"] = result["trade_date"].str[:4].astype(int)

    if persist:
        cols_out = [
            "trade_date", "board_id", "caliber", "level", "board_name", "n_factors",
            "composite", "composite_pct", "factors_used", "as_of_basis", "source",
            "fetched_at", "year",
        ]
        # 整分区替换：面板每次都覆盖全历史，upsert 会把「本次不再产出的板块」
        # 永久留在分区里（11-30 重建时就出现过 level='unknown' 的幽灵行，
        # 它还会把横截面分位带偏，导致驾驶舱与榜单口径不一致）。
        for year, chunk in result.groupby("year"):
            replace_year_partition(
                chunk[cols_out], "findings", DATASET,
                pk=("trade_date", "board_id"), source="p4.composite",
            )

    return {
        "status": "ok",
        "rows": int(len(result)),
        "dates": int(result["trade_date"].nunique()),
        "boards": int(result["board_id"].nunique()),
        "first_date": str(result["trade_date"].min()),
        "last_date": str(result["trade_date"].max()),
        "by_group": {
            f"{c}/{lv}": int(n)
            for (c, lv), n in result.groupby(["caliber", "level"])["board_id"].nunique().items()
        },
        "factors": factors,
        "factor_count": len(factors),
        "weights": {f: round(1.0 / len(factors), 4) for f in factors},
        "evaluation_start": "2020-01-02",
    }
