"""P5 逐期归因（Layer 5：``data/findings/attribution_*``）。

回答「A/W 的亏损期集中在什么市场状态？动量延续还是反转为主？」。

三张表
------
* ``attribution_periods``：A/W 每一期持仓的超额来源分解
  —— 把当期超额拆成「动量延续 / 动量反转 / 逆向补涨」三块，三者之和等于总超额。
* ``attribution_state``：按市场状态（000985 60 日趋势、板块 ret20 离散度）聚合的
  超额均值与胜率，用来回答「亏损集中在哪」。
* ``attribution_monthly_ir``：复合相对**等权对照**的逐月超额，以及累计信息比率。

分解口径（写进 DESIGN）
-----------------------
对每期选中的板块 i，记当期超额 ``e_i = r_i - r_bench``，权重 ``w_i = 1/N``：

* ``延续``：入选时 60 日动量为正 **且** 当期超额为正 —— 追动量追对了；
* ``反转``：入选时 60 日动量为正 **且** 当期超额为负 —— 追动量被反打；
* ``补涨``：入选时 60 日动量为负 **且** 当期超额为正 —— 复合信号从弱动量里捞到的东西；
* ``续跌``：入选时 60 日动量为负 **且** 当期超额为负。

四块之和 = ``Σ w_i · e_i`` = 当期超额。这样「动量延续还是反转为主」就是一个可加的
算术事实，而不是定性描述。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition
from .backtest import BASE_COST, TRACKS, BtContext, _board_ret, simulate

logger = get_logger(__name__)

PERIODS_DATASET = "attribution_periods"
STATE_DATASET = "attribution_state"
IR_DATASET = "attribution_monthly_ir"

TRACK = "A"
FREQ = "W"
BENCH = "000300"


def _market_state_series(ctx: BtContext, panel: pd.DataFrame) -> pd.DataFrame:
    """逐交易日的两个市场状态代理：000985 的 60 日趋势、csi L1 ret20 离散度。"""
    dates = pd.DataFrame({"trade_date": sorted(panel["trade_date"].unique())})

    bench = ctx.bench.get("000985")
    if bench is not None and len(bench) > 60:
        b = bench.sort_index()
        trend = (b / b.shift(60) - 1.0).rename("trend60").reset_index()
        trend.columns = ["trade_date", "trend60"]
        dates = dates.merge(trend, on="trade_date", how="left")
    else:
        dates["trend60"] = np.nan

    l1 = panel[(panel["caliber"] == "csi_exact") & (panel["level"] == "L1")]
    if not l1.empty and "ret20" in l1.columns:
        disp = l1.groupby("trade_date", observed=True)["ret20"].std().rename("dispersion").reset_index()
        dates = dates.merge(disp, on="trade_date", how="left")
    else:
        dates["dispersion"] = np.nan

    dates["state_trend"] = np.where(dates["trend60"] > 0, "trend_bull",
                                    np.where(dates["trend60"].notna(), "trend_bear", "unknown"))
    med = dates["dispersion"].median()
    dates["state_disp"] = np.where(dates["dispersion"] >= med, "disp_high",
                                   np.where(dates["dispersion"].notna(), "disp_low", "unknown"))
    return dates


def _momentum_map(panel: pd.DataFrame, track: str) -> pd.DataFrame:
    """每个 (板块, 交易日) 的 60 日动量，用于判定「延续 / 反转」。"""
    spec = TRACKS[track]
    caliber = spec["caliber"]
    sub = panel[(panel["caliber"] == caliber) & (panel["level"] == spec["level"])]
    return sub[["trade_date", "board_id", "ret60"]].dropna(subset=["ret60"])


def compute_attribution(
    ctx: BtContext, panel: pd.DataFrame, *, track: str = TRACK, freq: str = FREQ
) -> dict[str, Any]:
    periods = read_dataset("backtest_periods", "findings", date_col="rebalance_date")
    if periods.empty:
        return {"status": "missing_backtest_periods"}

    sub = periods[
        (periods["track"] == track) & (periods["freq"] == freq)
        & (periods["variant"] == "composite") & (periods["executable"] == False)  # noqa: E712
        & (periods["segment"] == "full")
    ].copy()
    if sub.empty:
        return {"status": "no_periods"}

    mom = _momentum_map(panel, track).rename(columns={"ret60": "ret60_at_pick"})
    bench = ctx.bench[BENCH]

    rows: list[dict[str, Any]] = []
    for rec in sub.itertuples(index=False):
        t, t_next = str(rec.rebalance_date), str(rec.next_date)
        selected = [b for b in str(rec.selected).split(",") if b]
        if not selected:
            continue
        w = 1.0 / len(selected)
        b0, b1 = bench.get(t), bench.get(t_next)
        bench_ret = float(b1 / b0 - 1.0) if b0 and b1 else 0.0

        buckets = {"momentum_continue": 0.0, "momentum_reversal": 0.0,
                   "catch_up": 0.0, "momentum_drag": 0.0}
        detail = []
        for b in selected:
            r = _board_ret(ctx, b, t, t_next)
            e = r - bench_ret
            m = mom[(mom["trade_date"] == t) & (mom["board_id"] == b)]["ret60_at_pick"]
            m60 = float(m.iloc[0]) if len(m) else np.nan
            if np.isnan(m60):
                bucket = "unknown"
            elif m60 > 0 and e > 0:
                bucket = "momentum_continue"
            elif m60 > 0 and e <= 0:
                bucket = "momentum_reversal"
            elif m60 <= 0 and e > 0:
                bucket = "catch_up"
            else:
                bucket = "momentum_drag"
            if bucket in buckets:
                buckets[bucket] += w * e
            detail.append(f"{b}:{e:+.4f}")

        rows.append({
            "track": track,
            "freq": freq,
            "rebalance_date": t,
            "next_date": t_next,
            "selected": ",".join(selected),
            "n_selected": len(selected),
            "net_return": float(rec.net_return),
            "bench_return": round(bench_ret, 6),
            "excess": round(float(rec.net_return) - bench_ret, 6),
            "momentum_continue": round(buckets["momentum_continue"], 6),
            "momentum_reversal": round(buckets["momentum_reversal"], 6),
            "catch_up": round(buckets["catch_up"], 6),
            "momentum_drag": round(buckets["momentum_drag"], 6),
            "per_board_excess": ";".join(detail),
            "fetched_at": now_utc_iso(),
            "year": int(t[:4]),
        })

    ap = pd.DataFrame(rows)
    if ap.empty:
        return {"status": "no_rows"}

    # ---- 与等权对照的逐月超额 + 信息比率 ----
    eq = simulate(ctx, track, freq, variant="equal", segment="full")
    eq_periods = pd.DataFrame(eq.get("periods") or [])
    ir_rows: list[dict[str, Any]] = []
    if not eq_periods.empty:
        comp = ap[["next_date", "net_return"]].rename(columns={"net_return": "comp"})
        eqp = eq_periods[["next_date", "net_return"]].rename(columns={"net_return": "equal"})
        merged = comp.merge(eqp, on="next_date", how="inner")
        merged["month"] = merged["next_date"].str[:7]
        merged["diff"] = merged["comp"] - merged["equal"]
        monthly = merged.groupby("month", observed=True).agg(
            comp=("comp", lambda s: float(np.prod(1.0 + s.to_numpy()) - 1.0)),
            equal=("equal", lambda s: float(np.prod(1.0 + s.to_numpy()) - 1.0)),
            n_periods=("diff", "size"),
        ).reset_index()
        monthly["excess_vs_equal"] = monthly["comp"] - monthly["equal"]
        sd = monthly["excess_vs_equal"].std(ddof=1)
        monthly["cum_excess"] = (1.0 + monthly["excess_vs_equal"]).cumprod() - 1.0
        monthly["ir_cum"] = (
            monthly["excess_vs_equal"].cumsum() / (sd * np.sqrt(np.arange(1, len(monthly) + 1)))
            if sd and sd > 0 else np.nan
        )
        monthly["ir_ann"] = round(float(monthly["excess_vs_equal"].mean() / sd * np.sqrt(12)), 4) if sd and sd > 0 else None
        monthly["track"] = track
        monthly["freq"] = freq
        monthly["fetched_at"] = ap["fetched_at"].iloc[0]
        monthly["year"] = monthly["month"].str[:4].astype(int)
        ir_rows = monthly.to_dict("records")

    # ---- 分市场状态 ----
    state = _market_state_series(ctx, panel)
    ap_state = ap.merge(state[["trade_date", "state_trend", "state_disp", "trend60", "dispersion"]],
                         left_on="rebalance_date", right_on="trade_date", how="left")
    state_rows: list[dict[str, Any]] = []
    for col in ("state_trend", "state_disp"):
        for name, grp in ap_state.groupby(col, observed=True):
            if not str(name) or name == "unknown":
                continue
            state_rows.append({
                "track": track,
                "freq": freq,
                "state_kind": col,
                "state": str(name),
                "n_periods": int(len(grp)),
                "mean_excess": round(float(grp["excess"].mean()), 5),
                "win_rate": round(float((grp["excess"] > 0).mean()), 4),
                "sum_excess": round(float(grp["excess"].sum()), 5),
                "mean_momentum_continue": round(float(grp["momentum_continue"].mean()), 5),
                "mean_momentum_reversal": round(float(grp["momentum_reversal"].mean()), 5),
                "mean_catch_up": round(float(grp["catch_up"].mean()), 5),
                "mean_momentum_drag": round(float(grp["momentum_drag"].mean()), 5),
                "fetched_at": ap["fetched_at"].iloc[0],
                "year": 2026,
            })

    totals = {
        "periods": int(len(ap)),
        "mean_excess": round(float(ap["excess"].mean()), 5),
        "win_rate": round(float((ap["excess"] > 0).mean()), 4),
        # 四桶用「每期平均贡献」而不是累计和：累计和会随期数放大，不可读
        "mean_momentum_continue": round(float(ap["momentum_continue"].mean()), 5),
        "mean_momentum_reversal": round(float(ap["momentum_reversal"].mean()), 5),
        "mean_catch_up": round(float(ap["catch_up"].mean()), 5),
        "mean_momentum_drag": round(float(ap["momentum_drag"].mean()), 5),
        "sum_excess": round(float(ap["excess"].sum()), 5),
        "loss_periods": int((ap["excess"] < 0).sum()),
    }
    # 四桶是「毛超额」分解（不含成本）；净超额还要扣掉交易成本。
    # 差额 = 累计成本拖累，必须显式给出，否则四桶之和与净超额对不上会被当成 bug。
    bucket_sum = float(
        ap[["momentum_continue", "momentum_reversal", "catch_up", "momentum_drag"]].sum().sum()
    )
    totals["bucket_sum"] = round(bucket_sum, 5)
    totals["cost_drag"] = round(float(ap["excess"].sum()) - bucket_sum, 5)
    totals["cost_rate"] = BASE_COST

    if ir_rows:
        ir_ann = ir_rows[0].get("ir_ann")
        totals["ir_ann_vs_equal"] = ir_ann

    return {
        "status": "ok",
        "periods": ap.to_dict("records"),
        "states": state_rows,
        "monthly": ir_rows,
        "totals": totals,
    }


def build_attribution(ctx: BtContext, panel: pd.DataFrame, *, persist: bool = True) -> dict[str, Any]:
    meta = compute_attribution(ctx, panel)
    if meta.get("status") != "ok":
        return meta

    if persist:
        ap = pd.DataFrame(meta["periods"])
        for year, chunk in ap.groupby("year"):
            upsert_year_partition(
                chunk, "findings", PERIODS_DATASET,
                pk=("track", "freq", "rebalance_date"), source="p5.attribution",
            )
        st = pd.DataFrame(meta["states"])
        if not st.empty:
            upsert_year_partition(
                st, "findings", STATE_DATASET, pk=("track", "freq", "state_kind", "state"),
                source="p5.attribution",
            )
        mo = pd.DataFrame(meta["monthly"])
        if not mo.empty:
            for year, chunk in mo.groupby("year"):
                upsert_year_partition(
                    chunk, "findings", IR_DATASET, pk=("track", "freq", "month"), source="p5.attribution"
                )

    return {
        "status": "ok",
        "periods": int(len(meta["periods"])),
        "states": len(meta["states"]),
        "monthly": len(meta["monthly"]),
        "totals": meta["totals"],
    }
