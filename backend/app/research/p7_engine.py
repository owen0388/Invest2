"""P7 三载体执行层模拟。

三种载体共用**同一条** W-buffer 板块选择序列、同一批调仓日、同一成本框架：

* ``board``：板块指数收益（理论收益，无载体摩擦）；
* ``etf``：板块 → ETF 的 as-of 动态映射收益；无可用 ETF 的板块按**现金**计；
* ``stock_role``：板块内按角色挑 N 只个股，带 A 股执行约束与分层成本。

A 股执行约束（加固#2，必修）
----------------------------
* **买入侧**：调仓日停牌、或收盘价触及涨停（``close >= up_limit``）→ **禁止买入**，
  顺延取角色排名的下一名；顺延后仍不足 N，缺额按**现金**计。
* **卖出侧**：调仓日停牌或跌停（``close <= down_limit``）→ **禁止卖出**，
  顺延到首个可卖交易日按当日收盘价卖出，并按真实持有期计成本。
  卖不掉期间的涨跌**留在组合里**，不假装已成交。

成本口径（加固#3，分段 + 分层）
------------------------------
个股单边成本 = 佣金 + 滑点（买入与卖出都收）+ 印花税（仅卖出）：

* 佣金：万分之三；
* 印花税：卖出，2023-08-28 前 0.1%，之后 0.05%；
* 滑点按 20 日均成交额分层：≥10 亿 0.05%、3~10 亿 0.10%、1~3 亿 0.20%、<1 亿 0.35%。

ETF / 板指沿用 P4/P6 的 0.1% 单边，不做分层——它们没有印花税，
且这是历史阶段一直用的口径，改动会破坏与 P4/P6 的可比性。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..db.lake import read_dataset
from .backtest import PERIODS_PER_YEAR, SEGMENTS, TRACKS, BtContext, _board_ret, _metrics

logger = get_logger(__name__)

# ---- 成本（预注册）----
COMMISSION = 0.0003
STAMP_BEFORE = 0.0010
STAMP_AFTER = 0.0005
STAMP_CUTOFF = "2023-08-28"
SLIPPAGE_TIERS = ((1e9, 0.0005), (3e8, 0.0010), (1e8, 0.0020), (0.0, 0.0035))
VEHICLE_COST = 0.001          # 板指/ETF 单边，与 P4/P6 一致

TOP_N_CHOICES = (3, 5)        # 预注册，禁止遍历其他 N
MAX_PER_BOARD_DIVISOR = 3     # 每块板上限 ceil(N/3)，防止单板块过度集中


def stamp_duty(day: str) -> float:
    return STAMP_BEFORE if str(day) < STAMP_CUTOFF else STAMP_AFTER


def slippage(amt20: float | None) -> float:
    if amt20 is None or not np.isfinite(amt20):
        return SLIPPAGE_TIERS[-1][1]
    for floor, rate in SLIPPAGE_TIERS:
        if amt20 >= floor:
            return rate
    return SLIPPAGE_TIERS[-1][1]


def buy_cost_rate(day: str, amt20: float | None) -> float:
    return COMMISSION + slippage(amt20)


def sell_cost_rate(day: str, amt20: float | None) -> float:
    return COMMISSION + slippage(amt20) + stamp_duty(day)


# ------------------------------------------------------------------ 选择序列
def load_selections(segment: str = "IS") -> pd.DataFrame:
    """读取 W-buffer 的板块选择序列（P6 预注册节奏，唯一切换依据）。"""
    df = read_dataset("p6_turnover_periods", "findings", date_col="rebalance_date")
    if df.empty:
        return df
    sub = df[(df["group"] == "W-buffer") & (df["segment"] == segment)].copy()
    sub = sub.sort_values("rebalance_date")
    sub["board_list"] = sub["selected"].astype(str).str.split(",")
    return sub[["rebalance_date", "next_date", "board_list"]].reset_index(drop=True)


# ------------------------------------------------------------------ 板指 / ETF
def simulate_vehicle(
    ctx: BtContext,
    selections: pd.DataFrame,
    *,
    vehicle: str,
    segment: str,
    track: str = "A",
    cost: float = VEHICLE_COST,
) -> dict[str, Any]:
    """板指或 ETF 载体：按给定选择序列等权持有，无个股级执行约束。"""
    if selections.empty:
        return {"metrics": {}, "periods": []}
    universe = set(ctx.tracks[track])
    lo, hi = SEGMENTS[segment]

    values: dict[str, float] = {}
    cash = 1.0
    invested = False
    rets_all: list[float] = []
    gross_all: list[float] = []
    date_all: list[str] = []
    bench_all: list[float] = []
    turn_all: list[float] = []
    cash_slots = 0
    total_slots = 0
    records: list[dict] = []
    last = str(selections["rebalance_date"].iloc[0])

    for rec in selections.itertuples(index=False):
        t, t_next = str(rec.rebalance_date), str(rec.next_date)
        boards = [b for b in rec.board_list if b in universe]
        if not boards:
            continue

        if invested:
            for b in list(values):
                r = _vehicle_ret(ctx, b, last, t, vehicle)
                values[b] *= 1.0 + r
            total = sum(values.values()) + cash
        else:
            total = cash

        cur_w = {b: v / total for b, v in values.items()} if total > 0 else {}
        cur_w["__cash__"] = cash / total if total > 0 else 1.0

        target: dict[str, float] = {}
        slots = len(boards)
        for b in boards:
            total_slots += 1
            if vehicle == "etf" and ctx.resolver is not None:
                res = ctx.resolver.resolve(b, ctx.track_caliber(track), t)
                if res.etf_code is None:
                    cash_slots += 1
                    continue
            target[b] = 1.0 / slots
        target_cash = 1.0 - sum(target.values())

        keys = set(cur_w) | set(target) | {"__cash__"}
        delta = sum(abs(target.get(k, 0.0) - cur_w.get(k, 0.0)) for k in keys if k != "__cash__")
        delta += abs(target_cash - cur_w.get("__cash__", 0.0))
        turnover = delta / 2.0
        total_after_cost = total * (1.0 - delta * cost)

        rets = {b: _vehicle_ret(ctx, b, t, t_next, vehicle) for b in target}
        gross = sum(target.get(b, 0.0) * rets.get(b, 0.0) for b in target)
        net = (1.0 + gross) * (1.0 - delta * cost) - 1.0

        values = {b: total_after_cost * target.get(b, 0.0) * (1.0 + rets.get(b, 0.0)) for b in target}
        cash = total_after_cost * target_cash
        invested = True
        last = t_next

        rets_all.append(net)
        gross_all.append(gross)
        date_all.append(t_next)
        turn_all.append(turnover)
        b0, b1 = ctx.bench["000300"].get(t), ctx.bench["000300"].get(t_next)
        bench_all.append(float(b1 / b0 - 1.0) if b0 and b1 else 0.0)
        records.append({
            "vehicle": vehicle, "track": track, "segment": segment,
            "rebalance_date": t, "next_date": t_next,
            "boards": ",".join(boards), "turnover": round(turnover, 4),
            "gross_return": round(gross, 6), "net_return": round(net, 6),
            "cash_weight": round(target_cash, 4),
        })

    return _finalize(rets_all, gross_all, date_all, bench_all, turn_all, records,
                    extra={"cash_slot_share": cash_slots / total_slots if total_slots else None})


def _vehicle_ret(ctx: BtContext, board: str, t0: str, t1: str, vehicle: str) -> float:
    if vehicle == "board":
        return _board_ret(ctx, board, t0, t1)
    code = ctx.resolver.resolve(board, "csi", t0).etf_code if ctx.resolver is not None else None
    if code is None:
        return 0.0
    r = ctx.resolver.return_between(code, t0, t1)
    return 0.0 if r is None else float(r)


def _finalize(rets, gross, dates, bench, turn, records, extra: dict | None = None) -> dict[str, Any]:
    if not rets:
        return {"metrics": {}, "periods": []}
    r = np.array(rets, dtype=float)
    g = np.array(gross, dtype=float)
    b = np.array(bench, dtype=float)
    ppy = PERIODS_PER_YEAR["W"]
    m = _metrics(r, b, ppy)
    gm = _metrics(g, b, ppy)
    m.update({
        "avg_turnover": round(float(np.mean(turn)), 4),
        "ann_turnover": round(float(np.mean(turn) * ppy), 2),
        "gross_total": round(float(np.prod(1.0 + g) - 1.0), 5),
        "net_total": round(float(np.prod(1.0 + r) - 1.0), 5),
        "gross_excess_ann_000300": gm.get("excess_ann"),
        "cost_drag_ann": round(float((m.get("excess_ann") or 0) - (gm.get("excess_ann") or 0)), 5),
    })
    if extra:
        m.update(extra)
    return {"metrics": m, "periods": records, "dates": list(dates),
            "returns": rets, "gross": gross, "bench": bench}


# ------------------------------------------------------------------ 个股引擎
def _load_market_panel(codes: list[str], start: str, end: str) -> dict[str, pd.DataFrame]:
    """一次读入需要的行情/涨跌停/停牌，并把每只票对齐到交易日历。

    停牌日 ``stock_daily`` 往往**没有这一行**。如果不补索引，``_c_close`` 取不到价，
    持有期收益会被记成 0，而复牌当天的跳空（±10%~±30%）从此永久消失。
    因此这里按交易日历 reindex：价格前向填充（估值连续），同时用 ``suspended`` /
    ``has_quote`` 两个标记保证「停牌日不可成交」。
    """
    px = read_dataset("stock_daily", "normalized", start=start, end=end, date_col="trade_date")
    px = px[px["ts_code"].isin(set(codes))].copy()
    for c in ("open", "high", "low", "close"):
        px[c] = pd.to_numeric(px[c], errors="coerce")

    lim = read_dataset("stock_limit", "normalized", start=start, end=end, date_col="trade_date")
    lim = lim[lim["ts_code"].isin(set(codes))].copy()
    for c in ("up_limit", "down_limit"):
        lim[c] = pd.to_numeric(lim[c], errors="coerce")

    sus = read_dataset("stock_suspend", "normalized", start=start, end=end, date_col="trade_date")
    sus = sus[sus["ts_code"].isin(set(codes))]

    # 复权因子：stock_daily.close 是**未复权价**，除权日直接算收益会出现假暴跌，
    # 必须用 close × adj_factor 构造后复权序列后再算收益率
    adj = read_dataset("stock_adj_factor", "normalized", start=start, end=end, date_col="trade_date")
    adj = adj[adj["ts_code"].isin(set(codes))].copy()
    adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")

    px["trade_date"] = px["trade_date"].astype(str)
    px = px.merge(adj[["trade_date", "ts_code", "adj_factor"]],
                  on=["trade_date", "ts_code"], how="left")
    px = px.sort_values(["ts_code", "trade_date"])
    px["adj_factor"] = px.groupby("ts_code", observed=True)["adj_factor"].ffill()
    px["adj_factor"] = pd.to_numeric(px["adj_factor"], errors="coerce").fillna(1.0)
    px["close_adj"] = px["close"] * px["adj_factor"]
    px["open_adj"] = pd.to_numeric(px["open"], errors="coerce") * px["adj_factor"]

    px = px.merge(lim[["trade_date", "ts_code", "up_limit", "down_limit"]],
                  on=["trade_date", "ts_code"], how="left")
    sus_pairs = set(zip(sus["trade_date"].astype(str), sus["ts_code"].astype(str)))
    px["suspended"] = [
        (d, c) in sus_pairs for d, c in zip(px["trade_date"], px["ts_code"])
    ]
    px["has_quote"] = True

    calendar = sorted(px["trade_date"].unique())
    out: dict[str, pd.DataFrame] = {}
    for code, g in px.groupby("ts_code", observed=True):
        g = g.drop_duplicates("trade_date", keep="last").set_index("trade_date").sort_index()
        full = g.reindex(calendar)
        no_quote = full["close"].isna()
        for col in ("close", "close_adj", "open", "open_adj", "up_limit", "down_limit", "adj_factor"):
            if col in full.columns:
                full[col] = full[col].ffill()
        full["has_quote"] = ~no_quote
        sus_flag = full["suspended"].fillna(False).astype(bool) if "suspended" in full.columns else False
        full["suspended"] = sus_flag | no_quote
        out[code] = full
    return out

def compile_panel(panel: dict[str, pd.DataFrame]) -> dict[str, dict[str, dict]]:
    """把行情面板编译成 {code: {date: {...}}}。

    原始实现每次都用 ``g.loc[day]`` 在 object 索引上做线性查找，
    1000 次随机对照下这是压倒性的瓶颈（单次 0.5s → 编译后约 20ms）。
    语义完全一致，只是换了查找方式。
    """
    out: dict[str, dict[str, dict]] = {}
    for code, g in panel.items():
        if g is None or g.empty:
            continue
        g2 = g[~g.index.duplicated(keep="last")]
        rows: dict[str, dict] = {}
        cols = {c: g2[c].to_numpy() for c in
                ("close_adj", "close", "open_adj", "up_limit", "down_limit", "suspended", "has_quote", "amount")
                if c in g2.columns}
        # 20 日均成交额在编译期一次算好，避免每次买入都回溯
        amt20 = None
        if "amount" in g2.columns:
            # amount 单位是**千元**，滑点分层阈值是**元**：不乘 1000 会让全市场
            # 一律落进最低档 0.35%，等于对所有票收惩罚性滑点。
            amt_series = pd.to_numeric(g2["amount"], errors="coerce") * 1000.0
            amt20 = amt_series.rolling(20, min_periods=1).mean().to_numpy()
        dates = g2.index.to_numpy()
        for i, d in enumerate(dates):
            rec = {k: v[i] for k, v in cols.items()}
            rec["amt20"] = amt20[i] if amt20 is not None else None
            rows[str(d)] = rec
        out[code] = rows
    return out


def _tradable_c(compiled: dict[str, dict[str, dict]], code: str, day: str, side: str) -> tuple[bool, str]:
    row = compiled.get(code, {}).get(day)
    if row is None:
        return False, "no_quote"
    if not bool(row.get("has_quote", True)):
        return False, "no_quote"
    if bool(row.get("suspended", False)):
        return False, "suspended"
    close = row.get("close")
    if close is None or not np.isfinite(close):
        return False, "no_quote"
    if side == "buy":
        up = row.get("up_limit")
        if up is not None and np.isfinite(up) and close >= up - 1e-6:
            return False, "limit_up"
    else:
        down = row.get("down_limit")
        if down is not None and np.isfinite(down) and close <= down + 1e-6:
            return False, "limit_down"
    return True, "ok"


def _tradable(panel: dict[str, pd.DataFrame], code: str, day: str, side: str) -> tuple[bool, str]:
    """返回 (是否可成交, 原因)。涨停/跌停用收盘价与限价比较，缺失数据一律视为不可买。"""
    g = panel.get(code)
    if g is None or day not in g.index:
        return False, "no_quote"
    row = g.loc[day]
    if row.ndim > 1:
        row = row.iloc[0]
    if bool(row.get("suspended", False)):
        return False, "suspended"
    close = row.get("close")
    if close is None or not np.isfinite(close):
        return False, "no_quote"
    # 涨跌停判断必须用**未复权价**与限价比较（限价本身就是当日的真实价格）
    if side == "buy":
        up = row.get("up_limit")
        if up is not None and np.isfinite(up) and close >= up - 1e-6:
            return False, "limit_up"
    else:
        down = row.get("down_limit")
        if down is not None and np.isfinite(down) and close <= down + 1e-6:
            return False, "limit_down"
    return True, "ok"



def build_stock_plan(
    selections: pd.DataFrame,
    roles: pd.DataFrame,
    *,
    role: str,
    top_n: int,
    random_pick: bool = False,
) -> list[dict[str, Any]]:
    """预编译每期的候选池与目标名单。

    把「按日期过滤 roles」这一步从每次模拟中提出来做一次：
    1000 次随机对照下，每期各做一次 DataFrame 布尔过滤是主要瓶颈（占 80%+ 时间）。
    """
    cap_per_board = max(1, int(np.ceil(top_n / MAX_PER_BOARD_DIVISOR)))
    key = {"leader": "ret20", "core": "circ_mv", "elastic": "np_yoy"}.get(role, "ret20")
    by_date = {str(k): v for k, v in roles.groupby("trade_date", observed=True)}
    plan: list[dict[str, Any]] = []

    for rec in selections.itertuples(index=False):
        t, t_next = str(rec.rebalance_date), str(rec.next_date)
        snap = by_date.get(t)
        if snap is None:
            continue
        boards = [b for b in rec.board_list]
        snap = snap[snap["board_id"].isin(boards)]
        if random_pick:
            cand = snap[~snap["is_excluded"].fillna(False)]
            plan.append({
                "t": t, "t_next": t_next, "boards": boards,
                "candidates": cand["ts_code"].to_numpy(),
                "target": None, "fallback": None,
            })
            continue
        cand = snap[snap[f"is_{role}"].fillna(False)]
        if cand.empty:
            plan.append({"t": t, "t_next": t_next, "boards": boards,
                         "candidates": np.array([], dtype=object), "target": [], "fallback": []})
            continue
        order = cand.sort_values(key, ascending=False)
        target: list[str] = []
        per_board: dict[str, int] = {}
        for r in order.itertuples(index=False):
            if len(target) >= top_n:
                break
            if per_board.get(r.board_id, 0) >= cap_per_board:
                continue
            target.append(r.ts_code)
            per_board[r.board_id] = per_board.get(r.board_id, 0) + 1
        fallback = [c for c in order["ts_code"].tolist() if c not in target]
        plan.append({
            "t": t, "t_next": t_next, "boards": boards,
            "candidates": order["ts_code"].to_numpy(),
            "target": target, "fallback": fallback,
        })
    return plan

def simulate_stock_portfolio(
    ctx: BtContext,
    selections: pd.DataFrame,
    roles: pd.DataFrame,
    *,
    role: str,
    top_n: int,
    segment: str,
    track: str = "A",
    seed: int | None = None,
    random_pick: bool = False,
    panel: dict[str, pd.DataFrame] | None = None,
    pool: pd.DataFrame | None = None,
    compiled: dict[str, dict[str, dict]] | None = None,
    plan: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按角色挑 N 只个股，带涨跌停/停牌约束与分层成本。

    ``random_pick=True`` 时在同一板块池的非排除成分里随机选 N 只（同池随机对照）。

    三条执行口径（与 ``docs/P7_DESIGN.md`` 对齐，旧实现有三处偏离）：

    1. **按交易日推进**，不是按调仓日推进。停牌/跌停被挡下的卖出，会在**首个可卖
       交易日**成交，而不是拖到下一个调仓日（旧实现最坏多拿一周）。
    2. **现金不透支**。单票预算 = ``min(total/top_n, 现金/剩余可买只数)``；
       旧实现固定按 ``total/top_n`` 扣款，保留仓位涨大后现金会变负 = 免费融资。
    3. **停牌期估值连续**。行情面板已按交易日历 reindex + 前向填充，复牌跳空
       计入复牌那一天，不再被 ``p0 is None -> r=0`` 永久抹掉。
    """
    if selections.empty or roles.empty:
        return {"metrics": {}, "periods": []}
    lo, hi = SEGMENTS[segment]
    calendar = [d for d in ctx.dates if lo <= d <= hi]
    if len(calendar) < 5:
        return {"metrics": {}, "periods": []}

    rng = np.random.default_rng(seed) if random_pick else None

    # 候选集合（用于预读行情）。``panel`` / ``pool`` 可由调用方预加载，
    # 否则 1000 次随机对照会重复读一遍 parquet，根本跑不完
    if pool is None:
        role_col = "is_excluded" if random_pick else f"is_{role}"
        pool = roles[roles["trade_date"].isin(set(selections["rebalance_date"].astype(str)))]
        pool = pool[~pool["is_excluded"].fillna(False)] if random_pick else pool[pool[role_col].fillna(False)]
    codes = sorted(pool["ts_code"].unique().tolist())
    if not codes:
        return {"metrics": {}, "periods": []}

    if compiled is None:
        if panel is None:
            panel = _load_market_panel(codes, calendar[0], calendar[-1])
        compiled = compile_panel(panel)

    if plan is None:
        plan = build_stock_plan(selections, roles, role=role, top_n=top_n, random_pick=random_pick)
    plan_by_t = {str(step["t"]): step for step in plan}

    positions: dict[str, float] = {}
    cash = 1.0
    pending_sells: set[str] = set()
    rets_all, gross_all, date_all, bench_all, turn_all, records = [], [], [], [], [], []
    blocked_buy = blocked_sell = fills = 0
    deferred_sell_days = 0            # 挂起后每个交易日重试的累计次数（诊断用）
    period: dict[str, Any] | None = None
    prev_day: str | None = None

    def _sell(code: str, day: str) -> float:
        """按当日收盘卖出；不可卖则挂起并返回 0。"""
        nonlocal cash, fills, blocked_sell, deferred_sell_days
        ok, _why = _tradable_c(compiled, code, day, "sell")
        if not ok:
            pending_sells.add(code)
            if code in positions:
                deferred_sell_days += 1
                blocked_sell += 1
            return 0.0
        value = positions.pop(code, 0.0)
        if value <= 0:
            return 0.0
        amt20 = _c_amt20(compiled, code, day)
        cash += value * (1.0 - sell_cost_rate(day, amt20))
        pending_sells.discard(code)
        fills += 1
        return value

    def _close_period(end_day: str) -> None:
        nonlocal period
        if period is None:
            return
        denom = float(period["denom"])
        total_end = sum(positions.values()) + cash
        net = total_end / denom - 1.0 if denom > 0 else 0.0
        gross = period["gross"] / denom if denom > 0 else 0.0
        turn = (period["spent"] + period["sold"]) / 2.0 / denom if denom > 0 else 0.0
        b0, b1 = ctx.bench["000300"].get(period["t"]), ctx.bench["000300"].get(end_day)
        bench_all.append(float(b1 / b0 - 1.0) if b0 and b1 else 0.0)
        rets_all.append(net)
        gross_all.append(gross)
        date_all.append(end_day)
        turn_all.append(turn)
        records.append({
            "vehicle": f"stock_{role}", "role": role, "top_n": top_n,
            "track": track, "segment": segment,
            "rebalance_date": period["t"], "next_date": end_day,
            "holdings": ",".join(sorted(positions)[:top_n * 2]),
            "n_holdings": len(positions), "n_target": period["n_target"],
            "cash_slots": period["cash_slots"], "blocked_buy": blocked_buy,
            "blocked_sell": blocked_sell, "turnover": round(turn, 4),
            # 现金权重是「负现金杠杆」的直接观测点：旧实现会算出 < 0
            "cash_weight": round(cash / total_end, 4) if total_end > 0 else 0.0,
            "gross_return": round(gross, 6), "net_return": round(net, 6),
        })
        period = None

    for day in calendar:
        # ---- 1) 逐日盯市（停牌日价格被 ffill 成常数，复牌当天一次性计入跳空）----
        if prev_day is not None and positions:
            pnl = 0.0
            for c in list(positions):
                p0 = _c_close(compiled, c, prev_day)
                p1 = _c_close(compiled, c, day)
                if p0 and p1 and p0 > 0:
                    r = p1 / p0 - 1.0
                    pnl += positions[c] * r
                    positions[c] *= (1.0 + r)
            if period is not None:
                period["gross"] += pnl

        step = plan_by_t.get(day)

        # ---- 2) 非调仓日：只重试挂起的卖出（首个可卖交易日成交）----
        if step is None and pending_sells:
            for c in sorted(pending_sells):
                if c in positions:
                    value = _sell(c, day)
                    if value and period is not None:
                        period["sold"] += value

        # ---- 3) 调仓日：结算上一期，然后换仓 ----
        if step is not None:
            _close_period(day)

            if random_pick:
                avail = step["candidates"]
                target = list(rng.choice(avail, size=min(top_n, len(avail)), replace=False)) if len(avail) else []
            else:
                target = list(step["target"])
            target = [str(c) for c in target]
            fallback = [str(c) for c in (step["fallback"] or []) if c not in positions]

            total = sum(positions.values()) + cash
            period = {"t": day, "denom": total, "gross": 0.0, "spent": 0.0, "sold": 0.0,
                      "n_target": len(target), "cash_slots": 0}

            # 卖出（不可卖则挂起，下一交易日起逐日重试）
            held = set(positions)
            to_sell = [c for c in held if c not in target]
            to_sell += [c for c in pending_sells if c in positions and c not in target]
            for c in sorted(set(to_sell)):
                value = _sell(c, day)
                if value:
                    period["sold"] += value

            total = sum(positions.values()) + cash

            # 买入：顺延队列只在「目标被涨停/停牌挡住」时启用，不池外补位
            held_now = set(positions)
            queue = [c for c in target if c not in held_now]
            used_fallback = 0
            while queue and len(positions) < top_n:
                c = queue.pop(0)
                ok, _why = _tradable_c(compiled, c, day, "buy")
                if not ok:
                    blocked_buy += 1
                    if used_fallback < len(fallback):
                        nxt = fallback[used_fallback]
                        used_fallback += 1
                        if nxt not in positions:
                            queue.insert(0, nxt)
                    continue
                if total <= 0 or cash <= 0:
                    break
                amt20 = _c_amt20(compiled, c, day)
                rate = buy_cost_rate(day, amt20)
                remaining_slots = max(1, top_n - len(positions))
                # 目标等权，但**绝不允许现金变负**（旧实现固定 total/top_n，会形成免费杠杆）
                budget = min(total / top_n, cash / remaining_slots)
                budget = min(budget, cash / (1.0 + rate))
                if budget <= 1e-12:
                    break
                positions[c] = budget
                cash -= budget * (1.0 + rate)
                period["spent"] += budget * (1.0 + rate)

            period["cash_slots"] = max(0, top_n - len(positions))

        prev_day = day

    # 最后一期没有「下一个调仓日」，用区间最后一天收盘
    if period is not None and period["t"] != calendar[-1]:
        _close_period(calendar[-1])

    out = _finalize(rets_all, gross_all, date_all, bench_all, turn_all, records)
    out["metrics"].update({
        "blocked_buy_events": blocked_buy,
        "blocked_sell_events": blocked_sell,
        "deferred_sell_day_retries": deferred_sell_days,
        "fills": fills,
        "role": role,
        "top_n": top_n,
        "random_pick": bool(random_pick),
        "seed": seed,
    })
    return out

def _c_close(compiled: dict[str, dict[str, dict]], code: str, day: str) -> float | None:
    row = compiled.get(code, {}).get(day)
    if row is None:
        return None
    v = row.get("close_adj")
    return float(v) if v is not None and np.isfinite(v) else None


def _c_amt20(compiled: dict[str, dict[str, dict]], code: str, day: str) -> float | None:
    """20 日均成交额：编译期已算好，这里是 O(1) 查表。"""
    row = compiled.get(code, {}).get(day)
    if row is None:
        return None
    v = row.get("amt20")
    return float(v) if v is not None and np.isfinite(v) else None


def _close(g: pd.DataFrame, day: str, col: str = "close_adj") -> float | None:
    """取复权价用于收益与估值；涨跌停判断另用 ``_raw_close``。"""
    if g is None or day not in g.index:
        return None
    v = g.loc[day, col]
    if isinstance(v, pd.Series):
        v = v.iloc[0]
    return float(v) if v is not None and np.isfinite(v) else None


def _raw_close(g: pd.DataFrame, day: str) -> float | None:
    return _close(g, day, col="close")


def _amt20(g: pd.DataFrame, day: str) -> float | None:
    if g is None or day not in g.index:
        return None
    idx = g.index.get_loc(day)
    window = g.iloc[max(0, idx - 19): idx + 1]["amount"]
    try:
        # 千元 -> 元，与 SLIPPAGE_TIERS 的阈值单位一致
        return float(pd.to_numeric(window, errors="coerce").mean()) * 1000.0
    except Exception:  # noqa: BLE001
        return None
