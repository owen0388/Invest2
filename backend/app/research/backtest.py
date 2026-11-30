"""P4 板块轮动历史回测（Layer 5：``data/findings/backtest_*``）。

分轨铁律（P4 指令第 3 节任务 3）：

| 轨 | 池 | 选数 | 用途 |
| :--- | :--- | :--- | :--- |
| A | `csi_exact` L1（10） | 3 | 大类行业轮动 |
| B | `csi_exact` L2（10） | 3 | 中盘细分轮动 |
| C | `sw_upper_bound` L1（31） | 5 | **仅同口径纵向对照**，绝不与 csi 合并解读 |

三轨各自独立出全套指标。跨层级（L1 与 L2）不混选：csi L2 里 9/10 是 L1 的 100% 子集，
混池会把同行业的仓位买重数倍。

两套结果口径（这是本模块最重要的设计）：

* **理论组合**：用板块指数收益结算。用于横向比较「信号质量」——复合 vs 随机 vs 等权 vs 单因子，
  四者都在同一结算方式下，比较才有意义。
* **可执行组合**：用 as-of 映射到的 ETF 收益结算，无 ETF 的板块按现金（收益 0）。
  用于回答「这套东西真能买到吗」。两者之差就是可执行性成本。
"""

from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, upsert_year_partition

logger = get_logger(__name__)

SUMMARY_DATASET = "backtest_summary"
RANDOM_DATASET = "backtest_random"
PERIODS_DATASET = "backtest_periods"
MONTHLY_DATASET = "backtest_monthly"

TRACKS: dict[str, dict] = {
    "A": {"caliber": "csi_exact", "level": "L1", "top": 3, "label": "csi_exact L1（10 选 3）"},
    "B": {"caliber": "csi_exact", "level": "L2", "top": 3, "label": "csi_exact L2（10 选 3）"},
    "C": {"caliber": "sw_upper_bound", "level": "L1", "top": 5, "label": "sw_upper_bound L1（31 选 5，仅同口径对照）"},
}

SEGMENTS: dict[str, tuple[str, str]] = {
    "2020-2022": ("2020-01-02", "2022-12-31"),
    "2023-2026": ("2023-01-01", "2099-12-31"),
    "full": ("2020-01-02", "2099-12-31"),
    # P5 增量切分（追加，不改动上面三段的边界，P4 结果因此完全不变）
    "IS1": ("2020-01-02", "2022-12-31"),
    "IS2": ("2023-01-01", "2024-06-30"),
    "IS": ("2020-01-02", "2024-06-30"),
    "OOS": ("2024-07-01", "2099-12-31"),
}
EVAL_START = "2020-01-02"  # 评估起点锁定，与 P3 可比（预热数据只进分位窗口）
BENCHMARKS = ("000300", "000985")
COST_LEVELS = (0.0005, 0.001, 0.0015)
BASE_COST = 0.001
RANDOM_SEEDS = 100
PERIODS_PER_YEAR = {"W": 52.0, "M": 12.0}


# ------------------------------------------------------------------ 上下文
class BtContext:
    """一次构建、多次模拟的共享数据。"""

    def __init__(self) -> None:
        self.dates: list[str] = []
        self.board_ret: pd.DataFrame | None = None      # 日收益，index=trade_date, columns=board_id
        self.board_close: pd.DataFrame | None = None
        self.comp: pd.DataFrame | None = None           # trade_date, board_id, composite_pct, q_ret60_pct, caliber, level
        self.bench: dict[str, pd.Series] = {}
        self.tracks: dict[str, list[str]] = {}
        self.rebalance: dict[str, list[str]] = {}
        self.resolver = None
        self._score_matrix: dict[tuple[str, str], pd.DataFrame] = {}
        self._comp_boards: set[str] | None = None

    @property
    def comp_boards(self) -> set[str]:
        """有复合信号覆盖的板块集合。未显式赋值时按 ctx.comp 惰性推导。"""
        if self._comp_boards is None:
            self._comp_boards = (
                set(self.comp["board_id"].astype(str)) if self.comp is not None else set()
            )
        return self._comp_boards

    @comp_boards.setter
    def comp_boards(self, value) -> None:
        self._comp_boards = set(value)

    # -------------------------------------------------- 构建
    @classmethod
    def build(cls, *, with_etf: bool = True, composite_dataset: str = "composite") -> "BtContext":
        """``composite_dataset`` 允许 P5 用同一套基建跑 V2（``composite_v2``），
        默认值保持 P4 行为完全不变。"""
        ctx = cls()
        trend = read_dataset("board_trend", "research", date_col="trade_date")
        if trend.empty:
            raise RuntimeError("board_trend 为空")
        comp = read_dataset(composite_dataset, "findings", date_col="trade_date")
        if comp.empty:
            raise RuntimeError(f"{composite_dataset} 为空：请先运行 scripts/refresh_findings.py")

        close = trend.pivot_table(index="trade_date", columns="board_id", values="close").sort_index()
        ctx.board_close = close
        ctx.board_ret = close.pct_change()
        ctx.dates = [str(d) for d in close.index]

        # 单因子对照用 q_ret60 的横截面分位（与复合信号同源、同 as-of）
        # trend 本身不带 level，从 composite 的板块层级映射补上
        level_map = comp.drop_duplicates("board_id").set_index("board_id")["level"]
        trend["level"] = trend["board_id"].map(level_map).fillna("L1")
        trend["q_ret60_pct"] = trend.groupby(["caliber", "level", "trade_date"])["ret60"].transform(
            lambda s: s.rank(pct=True)
        )
        ctx.comp_boards = set(comp["board_id"].astype(str))
        ctx.comp = comp.merge(
            trend[["trade_date", "board_id", "q_ret60_pct"]].assign(trade_date=lambda d: d["trade_date"].astype(str)),
            on=["trade_date", "board_id"],
            how="left",
        )

        idx = read_dataset("index_daily", "normalized", date_col="trade_date")
        for tag in BENCHMARKS:
            code = {"000300": "000300.SH", "000985": "000985.CSI"}[tag]
            sub = idx[idx["ts_code"] == code][["trade_date", "close"]].copy()
            sub["close"] = pd.to_numeric(sub["close"], errors="coerce")
            sub = sub.dropna().sort_values("trade_date")
            ctx.bench[tag] = sub.set_index(sub["trade_date"].astype(str))["close"].astype(float)

        # 层级取 composite 的 level（board_trend 本身不带 level），口径由 board_id 前缀再兜一层
        levels = comp.drop_duplicates("board_id").set_index("board_id")["level"]
        for key, spec in TRACKS.items():
            prefix = "csi:" if spec["caliber"] == "csi_exact" else "sw:"
            ctx.tracks[key] = sorted(
                b for b in trend["board_id"].unique().astype(str)
                if b.startswith(prefix) and levels.get(b) == spec["level"]
            )

        # 预先 pivot 成「日期 × 板块」的分数矩阵：回测每期取一行，避免每期全表扫描
        for track, boards in ctx.tracks.items():
            sub = ctx.comp[ctx.comp["board_id"].isin(boards)]
            for column in ("composite_pct", "q_ret60_pct"):
                pivot = sub.pivot_table(index="trade_date", columns="board_id", values=column)
                ctx._score_matrix[(track, column)] = pivot.sort_index()

        ctx.rebalance = {
            "W": _rebalance_dates(ctx.dates, "W"),
            "M": _rebalance_dates(ctx.dates, "M"),
        }

        if with_etf:
            from .etf_map import EtfResolver

            ctx.resolver = EtfResolver().load()
        return ctx

    # -------------------------------------------------- 查询
    def scores(self, track: str, day: str, column: str = "composite_pct") -> dict[str, float]:
        pivot = self._score_matrix.get((track, column))
        if pivot is None or day not in pivot.index:
            return {}
        row = pivot.loc[day].dropna()
        return {str(k): float(v) for k, v in row.items()}

    def track_caliber(self, track: str) -> str:
        return "csi" if TRACKS[track]["caliber"] == "csi_exact" else "sw"


def _rebalance_dates(dates: list[str], freq: str) -> list[str]:
    s = pd.Series(dates)
    dt = pd.to_datetime(s)
    if freq == "W":
        key = dt.dt.strftime("%G-%V")
    else:
        key = dt.dt.strftime("%Y-%m")
    return sorted(s.groupby(key).max().tolist())


# ------------------------------------------------------------------ 指标
def _metrics(returns: np.ndarray, bench: np.ndarray, ppy: float) -> dict[str, float]:
    n = len(returns)
    if n == 0:
        return {}
    curve = np.cumprod(1.0 + returns)
    total = float(curve[-1] - 1.0)
    ann = float((1.0 + total) ** (ppy / n) - 1.0) if n > 0 else np.nan
    vol = float(np.std(returns, ddof=1) * np.sqrt(ppy)) if n > 1 else np.nan
    sharpe = float(np.mean(returns) / np.std(returns, ddof=1) * np.sqrt(ppy)) if n > 1 and np.std(returns, ddof=1) > 0 else np.nan
    peak = np.maximum.accumulate(curve)
    dd = float(np.min(curve / peak - 1.0))
    bcurve = np.cumprod(1.0 + bench)
    btotal = float(bcurve[-1] - 1.0) if len(bcurve) else np.nan
    bann = float((1.0 + btotal) ** (ppy / n) - 1.0) if len(bcurve) else np.nan
    return {
        "periods": n,
        "total_return": round(total, 4),
        "ann_return": round(ann, 4),
        "ann_vol": round(vol, 4) if not np.isnan(vol) else None,
        "sharpe": round(sharpe, 3) if not np.isnan(sharpe) else None,
        "max_drawdown": round(dd, 4),
        "bench_total": round(btotal, 4) if not np.isnan(btotal) else None,
        "bench_ann": round(bann, 4) if not np.isnan(bann) else None,
        "excess_ann": round(ann - bann, 4) if not np.isnan(bann) else None,
        "win_rate": round(float((returns > 0).mean()), 4),
    }


def _monthly_series(period_returns: pd.Series, bench_returns: pd.Series) -> pd.Series:
    if period_returns.empty:
        return pd.Series(dtype=float)
    frame = pd.DataFrame({"r": period_returns, "b": bench_returns}).dropna()
    if frame.empty:
        return pd.Series(dtype=float)
    month = pd.to_datetime(frame.index).strftime("%Y-%m")
    port = frame.groupby(month)["r"].apply(lambda s: float(np.prod(1 + s) - 1))
    bm = frame.groupby(month)["b"].apply(lambda s: float(np.prod(1 + s) - 1))
    return (port - bm).round(6)


# ------------------------------------------------------------------ 模拟
def _board_ret(ctx: "BtContext", board: str, t0: str, t1: str) -> float:
    """板块 [t0, t1] 的持有期收益（端点价格，而不是 t1 当天单日收益）。"""
    px = ctx.board_close
    if px is None or board not in px.columns:
        return 0.0
    try:
        p0 = float(px.at[t0, board])
        p1 = float(px.at[t1, board])
    except (KeyError, ValueError):
        return 0.0
    if not np.isfinite(p0) or not np.isfinite(p1) or p0 <= 0:
        return 0.0
    return p1 / p0 - 1.0


def _pick(scores: dict[str, float], top_n: int, rng: np.random.Generator | None) -> list[str]:
    if not scores:
        return []
    if rng is not None:
        keys = sorted(scores)
        if len(keys) <= top_n:
            return keys
        return list(rng.choice(keys, size=top_n, replace=False))
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [b for b, _ in ordered[:top_n]]


def simulate(
    ctx: BtContext,
    track: str,
    freq: str,
    *,
    variant: str = "composite",
    cost: float = BASE_COST,
    segment: str = "full",
    seed: int | None = None,
    executable: bool = False,
    exec_lag: int = 0,
) -> dict:
    """跑一条轨 + 一个变体。返回指标、逐期记录、月度超额序列。

    ``exec_lag``：信号滞后天数，用于「零延迟成交」对照轨。

    主轨是「T 日收盘算分位 → T 日收盘价成交」，隐含了「收盘瞬间同时知道分数并成交」
    这个不现实的假设。``exec_lag=1`` 改成「用 T-1 的分位、T 日收盘成交」，等价于
    「隔日执行」；若结论在 lag=1 下仍然成立，说明不依赖那半秒的信息优势。

    为什么不做真 ``next_open``：``board_trend`` 只存收盘价，没有板块指数开盘价；
    要做开盘成交必须新增一层开盘价数据，属于新数据源而非修 bug。个股引擎侧
    （``p7_engine``）已经保留了 ``open_adj``，具备条件时可直接扩。
    """
    spec = TRACKS[track]
    top_n = spec["top"]
    lo, hi = SEGMENTS[segment]
    rb = [d for d in ctx.rebalance[freq] if lo <= d <= hi and d >= EVAL_START]
    if len(rb) < 3:
        return {"metrics": {}, "periods": [], "monthly": {}}

    column = "q_ret60_pct" if variant == "single_factor" else "composite_pct"
    rng = np.random.default_rng(seed) if variant == "random" else None

    universe = ctx.tracks[track]
    values: dict[str, float] = {}
    cash = 1.0
    invested = False
    records: list[dict] = []
    period_returns: list[float] = []
    period_dates: list[str] = []
    bench_series: dict[str, list[float]] = {tag: [] for tag in BENCHMARKS}
    turnovers: list[float] = []
    last_date = rb[0]
    unresolved = 0
    total_slots = 0
    date_pos = {d: idx for idx, d in enumerate(ctx.dates)}

    for i in range(len(rb) - 1):
        t, t_next = rb[i], rb[i + 1]

        # 1) 先让既有持仓漂移到 t（用上一期的持有期收益，而不是 t 当天单日收益）
        if invested:
            for b in list(values):
                values[b] *= 1.0 + _board_ret(ctx, b, last_date, t)
            total = sum(values.values()) + cash
        else:
            total = cash

        # 2) 当前权重
        cur_w = {b: v / total for b, v in values.items()} if total > 0 else {}
        cur_w["__cash__"] = cash / total if total > 0 else 1.0

        # 3) 选板（exec_lag 按交易日历 ctx.dates 回退 N 个交易日，而非回退 N 个调仓期）
        lag = max(0, int(exec_lag))
        if lag:
            pos = date_pos.get(t)
            if pos is None or pos - lag < 0:
                continue
            t_signal = ctx.dates[pos - lag]
        else:
            t_signal = t
        if variant == "equal":
            selected = [b for b in universe if b in ctx.comp_boards]
        else:
            scores = ctx.scores(track, t_signal, column)
            selected = _pick(scores, top_n, rng)
        selected = selected[: max(top_n, 1)] if variant != "equal" else selected

        # 4) 目标权重（executable 时无 ETF 的板块按现金）
        score_snap = ctx.scores(track, t_signal, column)
        target: dict[str, float] = {}
        etf_map: dict[str, str] = {}
        member_digest: dict[str, str] = {}
        for b in selected:
            total_slots += 1 if executable else 0
            if executable and ctx.resolver is not None:
                res = ctx.resolver.resolve(b, ctx.track_caliber(track), t)
                if res.etf_code is None:
                    unresolved += 1
                    continue
                etf_map[b] = res.etf_code
                _, members = ctx.resolver._members_asof(b, ctx.track_caliber(track), t)
                if members:
                    digest = hashlib.sha256(",".join(sorted(members)).encode()).hexdigest()[:12]
                    member_digest[b] = f"{digest}:{len(members)}"
            target[b] = 1.0 / max(len(selected), 1)

        target_cash = 1.0 - sum(target.values())

        # 5) 换手与成本
        keys = set(cur_w) | set(target) | {"__cash__"}
        delta = sum(abs(target.get(k, 0.0) - cur_w.get(k, 0.0)) for k in keys if k != "__cash__")
        delta += abs(target_cash - cur_w.get("__cash__", 0.0))
        turnover = delta / 2.0
        cost_amt = delta * cost
        total_after_cost = total * (1.0 - cost_amt)

        # 6) 结算本期收益
        if executable and ctx.resolver is not None:
            rets = {}
            for b, w in target.items():
                code = etf_map.get(b)
                r = ctx.resolver.return_between(code, t, t_next) if code else None
                rets[b] = 0.0 if r is None else float(r)
        else:
            rets = {b: _board_ret(ctx, b, t, t_next) for b in target}

        port_ret = sum(target.get(b, 0.0) * rets.get(b, 0.0) for b in target)
        cash_ret = 0.0
        gross = port_ret + target_cash * cash_ret
        net = (1.0 + gross) * (1.0 - cost_amt) - 1.0

        # 7) 更新持仓值
        values = {b: total_after_cost * target.get(b, 0.0) * (1.0 + rets.get(b, 0.0)) for b in target}
        cash = total_after_cost * target_cash
        invested = True

        period_returns.append(net)
        period_dates.append(str(t_next))
        last_date = t_next
        turnovers.append(turnover)
        for tag in BENCHMARKS:
            b0 = ctx.bench[tag].get(t)
            b1 = ctx.bench[tag].get(t_next)
            bench_series[tag].append(float(b1 / b0 - 1.0) if b0 and b1 else 0.0)

        records.append(
            {
                "track": track,
                "freq": freq,
                "variant": variant,
                "executable": executable,
                "segment": segment,
                "rebalance_date": t,
                "signal_date": t_signal,
                "exec_lag": exec_lag,
                "next_date": t_next,
                "selected": ",".join(selected),
                "score_snapshot": ";".join(
                    f"{b}={score_snap[b]:.4f}" for b in selected if b in score_snap
                ),
                "etf_map": ";".join(f"{b}={c}" for b, c in etf_map.items()),
                "members_digest": ";".join(f"{b}={d}" for b, d in member_digest.items()),
                "n_selected": len(selected),
                "n_executable": len(target),
                "target_weight": round(1.0 / max(len(selected), 1), 4),
                "turnover": round(turnover, 4),
                "cost_rate": cost,
                "cost": round(cost_amt, 6),
                "gross_return": round(gross, 6),
                "net_return": round(net, 6),
                "cash_weight": round(target_cash, 4),
            }
        )

    rets_arr = np.array(period_returns, dtype=float)
    ppy = PERIODS_PER_YEAR[freq]
    metrics = _metrics(rets_arr, np.array(bench_series["000300"]), ppy)
    metrics.update(
        {
            "track": track,
            "freq": freq,
            "variant": variant,
            "executable": executable,
            "segment": segment,
            "cost_rate": cost,
            "avg_turnover": round(float(np.mean(turnovers)), 4) if turnovers else None,
            "executable_ratio": round(1.0 - unresolved / total_slots, 4) if total_slots else None,
            "unresolved_slots": unresolved,
            "total_slots": total_slots,
            "seed": seed,
        }
    )
    for tag in BENCHMARKS:
        m = _metrics(rets_arr, np.array(bench_series[tag]), ppy)
        metrics[f"excess_ann_{tag}"] = m.get("excess_ann")

    monthly = _monthly_series(pd.Series(rets_arr, index=period_dates), pd.Series(bench_series["000300"], index=period_dates))
    return {"metrics": metrics, "periods": records, "monthly": monthly.to_dict()}


# ------------------------------------------------------------------ 批量
def run_all(ctx: BtContext, *, persist: bool = True) -> dict:
    summary_rows: list[dict] = []
    period_rows: list[dict] = []
    monthly_rows: list[dict] = []
    random_stats: list[dict] = []
    fetched_at = now_utc_iso()

    for track in TRACKS:
        for freq in ("W", "M"):
            for segment in ("2020-2022", "2023-2026", "full"):
                # 主策略（理论）+ 三个对照（理论）
                for variant in ("composite", "equal", "single_factor"):
                    out = simulate(ctx, track, freq, variant=variant, segment=segment, cost=BASE_COST)
                    if not out["metrics"]:
                        continue
                    row = dict(out["metrics"])
                    row.update({"family": "theoretical", "metrics_start": SEGMENTS[segment][0], "fetched_at": fetched_at})
                    summary_rows.append(row)
                    if variant == "composite":
                        period_rows.extend(out["periods"])
                        for month, value in out["monthly"].items():
                            monthly_rows.append(
                                {"track": track, "freq": freq, "variant": variant, "month": month,
                                 "excess_vs_000300": value, "fetched_at": fetched_at}
                            )

                # 随机对照：100 个种子，只在基准成本下跑
                seeds = []
                for seed in range(RANDOM_SEEDS):
                    out = simulate(ctx, track, freq, variant="random", segment=segment, cost=BASE_COST, seed=seed)
                    if out["metrics"]:
                        seeds.append(out["metrics"])
                if seeds:
                    ann = np.array([s["ann_return"] for s in seeds])
                    exc = np.array([s["excess_ann_000300"] for s in seeds if s.get("excess_ann_000300") is not None])
                    random_stats.append(
                        {
                            "track": track,
                            "freq": freq,
                            "segment": segment,
                            "seeds": len(seeds),
                            "ann_mean": round(float(ann.mean()), 4),
                            "ann_p05": round(float(np.percentile(ann, 5)), 4),
                            "ann_p95": round(float(np.percentile(ann, 95)), 4),
                            "excess_mean": round(float(exc.mean()), 4) if exc.size else None,
                            "excess_p95": round(float(np.percentile(exc, 95)), 4) if exc.size else None,
                        }
                    )

                # 可执行组合（ETF 结算）+ 成本敏感性
                for cost in COST_LEVELS:
                    out = simulate(ctx, track, freq, variant="composite", segment=segment, cost=cost, executable=True)
                    if not out["metrics"]:
                        continue
                    row = dict(out["metrics"])
                    row.update({"family": "executable", "metrics_start": SEGMENTS[segment][0], "fetched_at": fetched_at})
                    summary_rows.append(row)
                    if abs(cost - BASE_COST) < 1e-12:
                        period_rows.extend(out["periods"])

    summary = pd.DataFrame(summary_rows)
    periods = pd.DataFrame(period_rows)
    monthly = pd.DataFrame(monthly_rows)
    rnd = pd.DataFrame(random_stats)

    if persist and not summary.empty:
        summary["year"] = 2026
        upsert_year_partition(
            summary, "findings", SUMMARY_DATASET,
            pk=("track", "freq", "variant", "family", "segment", "cost_rate"), source="p4.backtest",
        )
    if persist and not periods.empty:
        periods["year"] = periods["next_date"].str[:4].astype(int)
        for year, chunk in periods.groupby("year"):
            upsert_year_partition(
                chunk, "findings", PERIODS_DATASET,
                pk=("track", "freq", "variant", "executable", "segment", "rebalance_date"), source="p4.backtest",
            )
    if persist and not rnd.empty:
        rnd = rnd.copy()
        rnd["fetched_at"] = fetched_at
        rnd["year"] = 2026
        upsert_year_partition(
            rnd, "findings", RANDOM_DATASET, pk=("track", "freq", "segment"), source="p4.backtest"
        )
    if persist and not monthly.empty:
        monthly["year"] = monthly["month"].str[:4].astype(int)
        for year, chunk in monthly.groupby("year"):
            upsert_year_partition(
                chunk, "findings", MONTHLY_DATASET,
                pk=("track", "freq", "variant", "month"), source="p4.backtest",
            )

    return {
        "status": "ok",
        "summary_rows": int(len(summary)),
        "period_rows": int(len(periods)),
        "monthly_rows": int(len(monthly)),
        "random": rnd.to_dict("records"),
        "tracks": {k: len(v) for k, v in ctx.tracks.items()},
        "rebalance_counts": {k: len(v) for k, v in ctx.rebalance.items()},
    }
