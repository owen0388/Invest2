"""P6 换手与频率结构诊断（Layer 5：``data/findings/p6_turnover_diag``）。

P5 归因发现：A/W 毛超额 +6.61%/年真实存在，但周频换手 0.532 带来的 -5.60%/年成本
把它吃掉了大半。本模块固定做 **3 组预设实验**（不是寻优），检验「低频」与
「持仓缓冲区」能留住多少毛超额。

三组预设（P6 指令已拍板，禁止遍历参数）
----------------------------------------
=============  ==========================================================
组            规则
=============  ==========================================================
W-hard         周频硬切：每周按复合分位取 Top 3，全换
M-hard / Q-hard 月频 / 季频硬切：Top 3，全换
W-buffer       周频检查 + 缓冲区：**排进 Top 2 才买，跌出 Top 5 才卖**，
               持仓上限 3，空余名额按排名补齐
=============  ==========================================================

「Top 2 进 / Top 5 出」是**唯一**测试的参数组合，不遍历 (m, n)。
缓冲区的意图是「强趋势进场、趋势未坏就持有」，从而在不改变选股逻辑的前提下降低换手。

同频随机对照（P6 指令修订#A）
-----------------------------
P4/P5 反复踩的坑是「随机组合高换手被成本吃垮」，于是复合组合靠低换手「跑赢随机」。
若对照用不同频率，这个假象会重演。因此每个实验组配**同频、同规则**的随机对照：

* W-hard ↔ 周频随机 Top 3
* M-hard ↔ 月频随机 Top 3
* Q-hard ↔ 季频随机 Top 3
* W-buffer ↔ **同缓冲规则**的随机（随机排名，但 Top2 进 / Top5 出的机制不变）

固定种子 ``range(1000)``，与 P5 一致。

净超额提升的拆分
----------------
``净超额提升 = 毛超额变化 + 成本变化``（两者都相对 W-hard 基准组）。
必须同时给出这两个分量，否则「提升了多少」无法归因——这是本任务的核心交付。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import replace_year_partition, upsert_year_partition
from .backtest import (
    BASE_COST,
    BENCHMARKS,
    PERIODS_PER_YEAR,
    SEGMENTS,
    TRACKS,
    BtContext,
    _board_ret,
    _metrics,
)
from .splits import RANDOM_SEED_COUNT, RANDOM_PERCENTILE, OOS_START, walk_forward_windows

logger = get_logger(__name__)

DATASET = "p6_turnover_diag"
WINDOW_DATASET = "p6_turnover_windows"

TRACK = "A"
ENTRY_TOP = 2
EXIT_TOP = 5
MAX_HOLD = 3

# 每年调仓次数：季频是 4 次/年，不能用「月频 ×4」来推（那是 48，会把年化放大 12 倍）
PERIODS_PER_YEAR_EXT = {"W1": 52.0, "M1": 12.0, "Q1": 4.0}

GROUPS: dict[str, dict[str, Any]] = {
    "W-hard": {"freq": "W1", "buffer": False, "label": "周频硬切（基准组）"},
    "M-hard": {"freq": "M1", "buffer": False, "label": "月频硬切"},
    "Q-hard": {"freq": "Q1", "buffer": False, "label": "季频硬切"},
    "W-buffer": {"freq": "W1", "buffer": True, "label": "周频 + 缓冲区（Top2 进 / Top5 出）"},
}


# ------------------------------------------------------------------ 调仓日
def quarter_ends(dates: list[str]) -> list[str]:
    s = pd.Series(dates)
    q = pd.to_datetime(s).dt.to_period("Q").astype(str)
    return sorted(s.groupby(q.values).max().tolist())


def rebalance_dates(ctx: BtContext, freq: str) -> list[str]:
    if freq == "W1":
        return list(ctx.rebalance["W"])
    if freq == "M1":
        return list(ctx.rebalance["M"])
    if freq == "Q1":
        return quarter_ends(ctx.dates)
    raise ValueError(f"unknown freq: {freq}")



def target_holdings(
    holdings: list[str],
    rank_of: pd.Series,
    scores: pd.Series,
    *,
    buffer: bool,
    top_n: int = MAX_HOLD,
    entry_top: int = ENTRY_TOP,
    exit_top: int = EXIT_TOP,
) -> list[str]:
    """目标持仓（纯函数，便于单测）。

    * 基线（``buffer=False``）：直接取分数最高的 top_n，全换；
    * 缓冲区（``buffer=True``）：已持仓且排名 <= exit_top 的保留（排名缺失也保留，
      信号缺失不等于卖出）；空余名额**优先**给排名 <= entry_top 的新面孔，
      仍不足则按排名补齐——持仓上限恒为 top_n，不留现金。
    """
    if not buffer:
        return list(scores.sort_values(ascending=False).index[:top_n])

    keep = [b for b in holdings if b not in rank_of.index or rank_of[b] <= exit_top]
    if len(keep) >= top_n:
        return keep[:top_n]

    ranked = list(scores.sort_values(ascending=False).index)
    entrants = [b for b in ranked if b not in keep and rank_of.get(b, 10**9) <= entry_top]
    for b in entrants:
        if len(keep) >= top_n:
            break
        keep.append(b)
    if len(keep) < top_n:
        for b in ranked:
            if len(keep) >= top_n:
                break
            if b not in keep:
                keep.append(b)
    return keep[:top_n]


# ------------------------------------------------------------------ 单组模拟
def simulate_group(
    ctx: BtContext,
    *,
    freq: str,
    buffer: bool,
    segment: str,
    cost: float = BASE_COST,
    seed: int | None = None,
    random_pick: bool = False,
    track: str = TRACK,
    top_n: int | None = None,
) -> dict[str, Any]:
    """跑一组。``random_pick=True`` 时用随机排名替代复合分位（同规则、同频）。

    ``track`` 可覆写（任务 3 固定 A 轨；P6 的 V3 对照需要按轨呈现）。
    """
    spec = TRACKS[track]
    if top_n is None:
        top_n = MAX_HOLD if track == TRACK else spec["top"]
    lo, hi = SEGMENTS[segment]
    rb = [d for d in rebalance_dates(ctx, freq) if lo <= d <= hi and d >= "2020-01-02"]
    if len(rb) < 3:
        return {"metrics": {}, "periods": []}

    universe = ctx.tracks[track]
    rng = np.random.default_rng(seed) if random_pick else None
    holdings: dict[str, float] = {}
    cash = 1.0
    invested = False
    records: list[dict] = []
    period_returns: list[float] = []
    period_dates: list[str] = []
    turnovers: list[float] = []
    gross_list: list[float] = []
    bench_series = {tag: [] for tag in BENCHMARKS}
    last_date = rb[0]

    for i in range(len(rb) - 1):
        t, t_next = rb[i], rb[i + 1]

        # 1) 既有持仓漂移到 t
        if invested:
            for b in list(holdings):
                holdings[b] *= 1.0 + _board_ret(ctx, b, last_date, t)
            total = sum(holdings.values()) + cash
        else:
            total = cash

        cur_w = {b: v / total for b, v in holdings.items()} if total > 0 else {}
        cur_w["__cash__"] = cash / total if total > 0 else 1.0

        # 2) 排名
        if random_pick:
            perm = rng.permutation(len(universe))
            ranks = pd.Series(perm, index=universe).rank(method="first")
            scores = pd.Series(1.0 / ranks.to_numpy(), index=universe)
        else:
            scores = pd.Series(ctx.scores(track, t), dtype=float).dropna()
            scores = scores[scores.index.isin(universe)]
        rank_of = scores.rank(ascending=False, method="first")

        # 3) 目标持仓
        selected = target_holdings(
            list(holdings), rank_of, scores, buffer=buffer, top_n=top_n
        )
        target = {b: 1.0 / max(len(selected), 1) for b in selected}
        target_cash = 1.0 - sum(target.values())

        # 4) 换手与成本
        keys = set(cur_w) | set(target) | {"__cash__"}
        delta = sum(abs(target.get(k, 0.0) - cur_w.get(k, 0.0)) for k in keys if k != "__cash__")
        delta += abs(target_cash - cur_w.get("__cash__", 0.0))
        turnover = delta / 2.0
        cost_amt = delta * cost
        total_after_cost = total * (1.0 - cost_amt)

        # 5) 结算
        rets = {b: _board_ret(ctx, b, t, t_next) for b in target}
        gross = sum(target.get(b, 0.0) * rets.get(b, 0.0) for b in target) + target_cash * 0.0
        net = (1.0 + gross) * (1.0 - cost_amt) - 1.0

        holdings = {b: total_after_cost * target.get(b, 0.0) * (1.0 + rets.get(b, 0.0)) for b in target}
        cash = total_after_cost * target_cash
        invested = True

        period_returns.append(net)
        gross_list.append(gross)
        period_dates.append(str(t_next))
        last_date = t_next
        turnovers.append(turnover)
        for tag in BENCHMARKS:
            b0, b1 = ctx.bench[tag].get(t), ctx.bench[tag].get(t_next)
            bench_series[tag].append(float(b1 / b0 - 1.0) if b0 and b1 else 0.0)

        records.append({
            "group": "",
            "track": track,
            "freq": freq,
            "buffer": buffer,
            "segment": segment,
            "rebalance_date": t,
            "next_date": t_next,
            "selected": ",".join(selected),
            "n_selected": len(selected),
            "turnover": round(turnover, 4),
            "cost": round(cost_amt, 6),
            "gross_return": round(gross, 6),
            "net_return": round(net, 6),
            "cash_weight": round(target_cash, 4),
        })

    rets_arr = np.array(period_returns, dtype=float)
    gross_arr = np.array(gross_list, dtype=float)
    ppy = PERIODS_PER_YEAR_EXT[freq]
    metrics = _metrics(rets_arr, np.array(bench_series["000300"]), ppy)
    metrics.update({
        "freq": freq,
        "buffer": buffer,
        "segment": segment,
        "cost_rate": cost,
        "avg_turnover": round(float(np.mean(turnovers)), 4) if turnovers else None,
        "ann_turnover": round(float(np.mean(turnovers) * ppy), 3) if turnovers else None,
        "gross_total": round(float(np.prod(1.0 + gross_arr) - 1.0), 5),
        "net_total": round(float(np.prod(1.0 + rets_arr) - 1.0), 5),
    })
    # 成本拖累 = 净 − 毛（同一结算口径下的差额）
    metrics["cost_drag"] = round(float(metrics["net_total"] - metrics["gross_total"]), 5)
    for tag in BENCHMARKS:
        m = _metrics(rets_arr, np.array(bench_series[tag]), ppy)
        metrics[f"excess_ann_{tag}"] = m.get("excess_ann")
        gm = _metrics(gross_arr, np.array(bench_series[tag]), ppy)
        metrics[f"gross_excess_ann_{tag}"] = gm.get("excess_ann")
    return {"metrics": metrics, "periods": records, "dates": period_dates,
            "returns": period_returns, "gross": gross_list, "bench": bench_series}


def random_percentile(
    ctx: BtContext, *, freq: str, buffer: bool, segment: str, seeds: int
) -> dict[str, Any]:
    """同频、同规则的随机零分布。"""
    exc = []
    for seed in range(seeds):
        out = simulate_group(ctx, freq=freq, buffer=buffer, segment=segment, seed=seed, random_pick=True)
        m = out.get("metrics") or {}
        if m and m.get("excess_ann_000300") is not None:
            exc.append(float(m["excess_ann_000300"]))
    arr = np.array(exc, dtype=float)
    return {
        "seeds": int(arr.size),
        "mean": round(float(arr.mean()), 4) if arr.size else None,
        "p95": round(float(np.percentile(arr, 95)), 4) if arr.size else None,
        "p99_2": round(float(np.percentile(arr, RANDOM_PERCENTILE)), 4) if arr.size else None,
    }


# ------------------------------------------------------------------ 市场状态
def _state_by_date(ctx: BtContext) -> pd.DataFrame:
    b = ctx.bench.get("000985")
    out = pd.DataFrame({"trade_date": sorted(ctx.dates)})
    if b is not None and len(b) > 60:
        s = b.sort_index()
        trend = (s / s.shift(60) - 1.0).rename("trend60").reset_index()
        trend.columns = ["trade_date", "trend60"]
        out = out.merge(trend, on="trade_date", how="left")
    else:
        out["trend60"] = np.nan
    out["state_trend"] = np.where(out["trend60"] > 0, "trend_bull",
                                  np.where(out["trend60"].notna(), "trend_bear", "unknown"))
    return out


# ------------------------------------------------------------------ 主流程
def run_turnover_diag(ctx: BtContext, *, persist: bool = True, seeds: int = RANDOM_SEED_COUNT) -> dict[str, Any]:
    rows: list[dict] = []
    period_rows: list[dict] = []
    window_rows: list[dict] = []
    fetched_at = now_utc_iso()

    # 段标签 -> SEGMENTS 键。2024-07-01 之后一律打 BURNED_OOS 标签（P5 已烧毁该段）
    segments = (("IS", "IS"), ("BURNED_OOS", "OOS"))
    states = _state_by_date(ctx)
    wf_windows = [w for w in walk_forward_windows(ctx.dates) if not w.oos]

    for group, spec in GROUPS.items():
        for seg_label, seg_key in segments:
            out = simulate_group(ctx, freq=spec["freq"], buffer=spec["buffer"], segment=seg_key)
            m = out.get("metrics") or {}
            if not m:
                continue
            rnd = random_percentile(ctx, freq=spec["freq"], buffer=spec["buffer"],
                                    segment=seg_key, seeds=seeds)

            # 同频等权：全部板块等权持有，检查点与实验组一致
            lo, hi = SEGMENTS[seg_key]
            rb = [d for d in rebalance_dates(ctx, spec["freq"]) if lo <= d <= hi and d >= "2020-01-02"]
            eq_rets, eq_bench = [], []
            for i in range(len(rb) - 1):
                t, t_next = rb[i], rb[i + 1]
                eq_rets.append(float(np.mean([_board_ret(ctx, b, t, t_next) for b in ctx.tracks[TRACK]])))
                b0, b1 = ctx.bench["000300"].get(t), ctx.bench["000300"].get(t_next)
                eq_bench.append(float(b1 / b0 - 1.0) if b0 and b1 else 0.0)
            eq_m = _metrics(np.array(eq_rets), np.array(eq_bench), PERIODS_PER_YEAR_EXT[spec["freq"]])
            # 等权毛=净（无换手），成本为 0
            eq_excess = eq_m.get("excess_ann")

            rows.append({
                "group": group,
                "label": spec["label"],
                "freq": spec["freq"].rstrip("1"),
                "buffer": spec["buffer"],
                "segment": seg_label,
                "oos_label": "BURNED_OOS" if seg_label == "BURNED_OOS" else "",
                "ann_return": m.get("ann_return"),
                "gross_ann": round(float((1.0 + m["gross_total"]) ** (PERIODS_PER_YEAR_EXT[spec["freq"]] / max(m["periods"], 1)) - 1.0), 5),
                "net_total": m.get("net_total"),
                "gross_total": m.get("gross_total"),
                "cost_drag_total": m.get("cost_drag"),
                # 年化成本拖累：跨频率比较必须用年化，累计值没有可比性
                "cost_drag_ann": round(
                    float((1.0 + m["net_total"]) ** (PERIODS_PER_YEAR_EXT[spec["freq"]] / max(m["periods"], 1))
                          - (1.0 + m["gross_total"]) ** (PERIODS_PER_YEAR_EXT[spec["freq"]] / max(m["periods"], 1))), 5
                ),
                "excess_ann_000300": m.get("excess_ann_000300"),
                "gross_excess_ann_000300": m.get("gross_excess_ann_000300"),
                "excess_ann_000985": m.get("excess_ann_000985"),
                "equal_excess_ann": eq_excess,
                "excess_vs_equal": round(float(m.get("excess_ann_000300") or 0) - float(eq_excess or 0), 5),
                "avg_turnover": m.get("avg_turnover"),
                "ann_turnover": m.get("ann_turnover"),
                "sharpe": m.get("sharpe"),
                "max_drawdown": m.get("max_drawdown"),
                "periods": m.get("periods"),
                "random_mean": rnd["mean"],
                "random_p99_2": rnd["p99_2"],
                "beat_equal": bool((m.get("excess_ann_000300") or 0) > (eq_excess or 0)),
                "beat_random_p99_2": bool((m.get("excess_ann_000300") or 0) > (rnd["p99_2"] or 9e9)),
                "seeds": rnd["seeds"],
                "fetched_at": fetched_at,
            })

            for rec in out["periods"]:
                rec["group"] = group
                rec["segment"] = seg_label
                rec["oos_label"] = "BURNED_OOS" if seg_label == "BURNED_OOS" else ""
                rec["fetched_at"] = fetched_at
            period_rows.extend(out["periods"])

            # 分市场状态（IS 段）
            if seg_label == "IS":
                pr = pd.DataFrame({
                    "next_date": out["dates"], "net": out["returns"], "gross": out["gross"],
                    "bench": out["bench"]["000300"],
                })
                pr = pr.merge(states[["trade_date", "state_trend"]], left_on="next_date",
                              right_on="trade_date", how="left")
                pr["excess"] = pr["net"] - pr["bench"]
                for st, grp in pr.groupby("state_trend", observed=True):
                    if st == "unknown":
                        continue
                    rows.append({
                        "group": group, "label": spec["label"], "freq": spec["freq"].rstrip("1"),
                        "buffer": spec["buffer"], "segment": f"IS/{st}", "oos_label": "",
                        "ann_return": None,
                        # 年化系数必须跟着**该组自己的**调仓频率走：季频一年 4 次，
                        # 用 52 会把季频的每期超额放大 13 倍
                        "excess_ann_000300": round(
                            float(grp["excess"].mean() * PERIODS_PER_YEAR_EXT[spec["freq"]]), 5
                        ),
                        "avg_turnover": m.get("avg_turnover"), "periods": int(len(grp)),
                        "beat_equal": None, "beat_random_p99_2": None, "fetched_at": fetched_at,
                    })

                # IS Walk-Forward 逐窗（用同一串路径相关收益，按窗聚合）
                pr_all = pd.DataFrame({"next_date": out["dates"], "net": out["returns"],
                                       "gross": out["gross"], "bench": out["bench"]["000300"]})
                for w in wf_windows:
                    sub = pr_all[(pr_all["next_date"] >= w.hold_start) & (pr_all["next_date"] <= w.hold_end)]
                    if sub.empty:
                        continue
                    window_rows.append({
                        "group": group,
                        "window": w.index,
                        "hold_start": w.hold_start,
                        "hold_end": w.hold_end,
                        "port_return": round(float(np.prod(1.0 + sub["net"]) - 1.0), 6),
                        "gross_return": round(float(np.prod(1.0 + sub["gross"]) - 1.0), 6),
                        "bench_return": round(float(np.prod(1.0 + sub["bench"]) - 1.0), 6),
                        "excess_vs_bench": round(float(np.prod(1.0 + sub["net"]) - np.prod(1.0 + sub["bench"])), 6),
                        "oos_label": "",
                        "fetched_at": fetched_at,
                    })

    df = pd.DataFrame(rows)
    if df.empty:
        return {"status": "no_rows"}

    # ---- 拆分：相对 W-hard 的净超额提升 = 毛超额变化 + 成本变化 ----
    base = df[(df["group"] == "W-hard") & (df["segment"] == "IS")]
    decomposition = []
    if not base.empty:
        b = base.iloc[0]
        for group in GROUPS:
            if group == "W-hard":
                continue
            cur = df[(df["group"] == group) & (df["segment"] == "IS")]
            if cur.empty:
                continue
            c = cur.iloc[0]
            # 全部用「年化超额」口径，三项才能严格闭合：
            # 净超额 = 毛超额(相对基准) + 成本拖累(净−毛)，因此 d_net = d_gross + d_cost
            d_gross = float(c["gross_excess_ann_000300"] or 0) - float(b["gross_excess_ann_000300"] or 0)
            d_net = float(c["excess_ann_000300"] or 0) - float(b["excess_ann_000300"] or 0)
            d_cost = d_net - d_gross
            decomposition.append({
                "group": group,
                "net_change_pp": round(d_net * 100, 2),
                "gross_change_pp": round(d_gross * 100, 2),
                "cost_change_pp": round(d_cost * 100, 2),
                "cost_from": round(float(b["cost_drag_ann"] or 0) * 100, 2),
                "cost_to": round(float(c["cost_drag_ann"] or 0) * 100, 2),
                # 换手一律用**年化**口径：每期换手率跨频率不可比（月频每期换手更高，
                # 但一年只换 12 次）
                "turnover_from": b["ann_turnover"],
                "turnover_to": c["ann_turnover"],
                "check_sum_pp": round((d_gross + d_cost) * 100, 2),
            })

    if persist and not df.empty:
        out = df.copy()
        out["year"] = 2026
        replace_year_partition(
            out, "findings", DATASET,
            pk=("group", "segment"), source="p6.turnover",
        )
        if window_rows:
            wdf = pd.DataFrame(window_rows)
            wdf["year"] = 2026
            replace_year_partition(
                wdf, "findings", WINDOW_DATASET, pk=("group", "window"), source="p6.turnover"
            )
        if period_rows:
            pdf = pd.DataFrame(period_rows)
            pdf["year"] = pdf["next_date"].str[:4].astype(int)
            for _y, chunk in pdf.groupby("year"):
                replace_year_partition(
                    chunk, "findings", "p6_turnover_periods",
                    pk=("group", "segment", "rebalance_date"), source="p6.turnover",
                )

    return {
        "status": "ok",
        "rows": df.to_dict("records"),
        "decomposition": decomposition,
        "windows": int(len(window_rows)),
        "n_windows": len(wf_windows),
        "seeds": seeds,
    }


def apply_drawdown_breaker(
    returns: np.ndarray,
    *,
    trigger_dd: float = -0.12,
    release_dd: float = -0.06,
    reduced_exposure: float = 0.5,
) -> tuple[np.ndarray, dict[str, Any]]:
    """组合极端回撤熔断对照工具（纯函数）。

    当策略净值相对历史峰值回撤 <= ``trigger_dd`` 时，下一期仓位降至 ``reduced_exposure``；
    直到策略原始净值回撤修复至 >= ``release_dd`` 后恢复满仓。
    """
    arr = np.asarray(returns, dtype=float)
    if arr.size == 0:
        return arr.copy(), {"triggered_periods": 0, "trigger_events": 0, "max_dd_before": 0.0, "max_dd_after": 0.0}
    out = np.empty_like(arr)
    raw_nav, raw_peak = 1.0, 1.0
    adj_nav, adj_peak = 1.0, 1.0
    raw_max_dd, adj_max_dd = 0.0, 0.0
    active = False
    triggered_periods = 0
    trigger_events = 0
    for i, r in enumerate(arr):
        exp = reduced_exposure if active else 1.0
        if active:
            triggered_periods += 1
        adj_r = float(r) * exp
        out[i] = adj_r
        raw_nav *= 1.0 + float(r)
        raw_peak = max(raw_peak, raw_nav)
        raw_dd = raw_nav / raw_peak - 1.0
        raw_max_dd = min(raw_max_dd, raw_dd)
        adj_nav *= 1.0 + adj_r
        adj_peak = max(adj_peak, adj_nav)
        adj_max_dd = min(adj_max_dd, adj_nav / adj_peak - 1.0)
        if not active and raw_dd <= trigger_dd:
            active = True
            trigger_events += 1
        elif active and raw_dd >= release_dd:
            active = False
    return out, {
        "triggered_periods": triggered_periods,
        "trigger_events": trigger_events,
        "max_dd_before": round(float(raw_max_dd), 4),
        "max_dd_after": round(float(adj_max_dd), 4),
    }


def refresh_w_buffer_only(ctx: BtContext | None = None, *, persist: bool = True) -> dict[str, Any]:
    """轻量日更入口：仅推进 ``W-buffer`` 持仓明细，不跑 1000 次随机对照。

    用于日常调度 ``composite_only`` 模式，避免 ``p6_turnover_periods`` 随周度收盘停滞；
    按 ``(group, segment, rebalance_date)`` upsert，不动 W-hard / M-hard / Q-hard 已验收行。
    """
    ctx = ctx or BtContext.build(with_etf=False)
    fetched_at = now_utc_iso()
    period_rows: list[dict[str, Any]] = []
    for seg_label, seg_key in (("IS", "IS"), ("BURNED_OOS", "OOS")):
        out = simulate_group(ctx, freq="W1", buffer=True, segment=seg_key)
        for rec in out.get("periods") or []:
            rec["group"] = "W-buffer"
            rec["segment"] = seg_label
            rec["oos_label"] = "BURNED_OOS" if seg_label == "BURNED_OOS" else ""
            rec["fetched_at"] = fetched_at
            period_rows.append(rec)

    if not period_rows:
        return {"status": "no_rows", "rows": 0}

    pdf = pd.DataFrame(period_rows)
    pdf["year"] = pdf["next_date"].str[:4].astype(int)
    if persist:
        for _y, chunk in pdf.groupby("year"):
            upsert_year_partition(
                chunk, "findings", "p6_turnover_periods",
                pk=("group", "segment", "rebalance_date"), source="p6.turnover.w_buffer",
            )
    return {
        "status": "ok",
        "rows": int(len(pdf)),
        "last_rebalance": str(pdf["rebalance_date"].max()),
    }
