"""P7 价格口径专项审计（三项核查 + 三套价格分工声明）。

三项核查全部现场计算，报告只引用本模块输出，不写死数字：

1. **个股收益来源**：P7 引擎用的是 ``stock_daily.close × stock_adj_factor``，
   与 ``stock_daily_bwd.close_bwd`` 数学等价。用「除权日 ret20」与
   「``pct_chg`` 链乘」逐日比对，并给出误用未复权价的偏差幅度。
2. **ETF 收益**：``etf_daily.close × etf_adj_factor``（``EtfResolver._adj_close``），
   抽有分红的红利类 ETF 验证，确认没有漏乘复权因子。
3. **分红口径差异**：板指与 000300.SH 是**价格指数**（不含分红），
   个股与 ETF 是**全收益**（含分红）。量化这一差异的方向与量级，
   如实披露，不为了对齐口径去换全收益基准。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..db.lake import layer_dir, read_dataset

# ---------------------------------------------------------------- 常量（预注册）

IS_START, IS_END = "2020-01-02", "2024-06-30"

# 「含分红的股票」判定：复权因子跳变 >= 2%，即实质分红/送转，不是四舍五入噪声
MATERIAL_DIVIDEND_RATIO = 1.02
SAMPLE_SIZE = 5
AUDIT_SEED = 20240101

# 三套价格的分工：写进报告，避免以后有人拿错一套去算收益
PRICE_SETS: tuple[dict[str, str], ...] = (
    {
        "price_set": "个股载体收益与持仓估值",
        "source": "stock_daily.close × stock_adj_factor",
        "equivalent": "stock_daily_bwd.close_bwd（列级等价，差 0）",
        "caliber": "后复权 / 全收益（含分红送转）",
        "used_for": "个股组合的持有期收益、持仓估值",
    },
    {
        "price_set": "角色特征（ret20 / dd20）",
        "source": "stock_daily.close × stock_adj_factor",
        "equivalent": "—",
        "caliber": "后复权 / 全收益（2026-11-26 口径变更后）",
        "used_for": "板块内角色分层（leader/core/elastic）的 20 日回看窗特征",
    },
    {
        "price_set": "涨跌停与停牌判定",
        "source": "stock_daily.close（未复权）、stock_limit.up_limit/down_limit、stock_suspend",
        "equivalent": "—",
        "caliber": "当日真实成交价（未复权）",
        "used_for": "买入禁涨停、卖出禁跌停；限价本身是当日真实价格，不能复权后再比",
    },
    {
        "price_set": "ETF 载体收益",
        "source": "etf_daily.close × etf_adj_factor",
        "equivalent": "—",
        "caliber": "全收益（含分红）",
        "used_for": "ETF 载体收益、载体质量画像的折溢价与跟踪误差",
    },
    {
        "price_set": "板指与基准",
        "source": "board_trend.close（中证/申万指数收盘）、index_daily 000300.SH",
        "equivalent": "—",
        "caliber": "价格指数（不含分红）",
        "used_for": "板块载体收益、全部超额计算的基准",
    },
    {
        "price_set": "前端展示价（P8 起）",
        "source": "stock_daily.close × (adj_factor_t / adj_factor_latest)",
        "equivalent": "—",
        "caliber": "动态前复权（`v_close_fwd`，最新价等于真实价）",
        "used_for": "看板 K 线与当前价展示，与回测 bwd 口径分离",
    },
)


# ---------------------------------------------------------------- 工具

def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _instrument_names() -> dict[str, str]:
    """provider_code -> name。只用于把样本标成「红利类/其他」，不参与任何计算。"""
    try:
        from sqlalchemy import select

        from ..db.models import InstrumentMaster
        from ..db.sqlite import session_scope

        with session_scope() as session:
            rows = session.execute(
                select(InstrumentMaster.provider_code, InstrumentMaster.name)
            ).all()
        return {str(c): str(n) for c, n in rows}
    except Exception:  # noqa: BLE001
        return {}


def _dividend_etf_codes() -> set[str]:
    return {c for c, n in _instrument_names().items() if ("红利" in n or "股息" in n)}


def _etf_name(code: str) -> str:
    return _instrument_names().get(code, "")


def _load_adj(start: str, end: str) -> pd.DataFrame:
    adj = read_dataset("stock_adj_factor", "normalized", start=start, end=end, date_col="trade_date")
    if adj.empty:
        return adj
    adj["adj_factor"] = _num(adj["adj_factor"])
    adj = adj.dropna(subset=["adj_factor"])
    return adj.sort_values(["ts_code", "trade_date"], kind="mergesort")


def dividend_events(adj: pd.DataFrame) -> pd.DataFrame:
    """复权因子跳变日 = 除权除息日。``ratio`` = 跳变后的累计因子比，约等于分红送转力度。"""
    if adj.empty:
        return pd.DataFrame(columns=["ts_code", "trade_date", "ratio"])
    prev = adj.groupby("ts_code", observed=True)["adj_factor"].shift()
    out = adj[adj["adj_factor"].ne(prev) & prev.notna()].copy()
    out["ratio"] = out["adj_factor"] / prev[out.index]
    return out[["ts_code", "trade_date", "ratio"]].reset_index(drop=True)


# ---------------------------------------------------------------- 核查 ①：个股
def audit_stock_prices(*, sample: int = SAMPLE_SIZE, seed: int = AUDIT_SEED) -> dict[str, Any]:
    """个股收益来源核查：复权价 vs pct_chg 链乘（全库 + 5 只样本）。"""
    adj = _load_adj(IS_START, IS_END)
    if adj.empty:
        return {"status": "missing"}

    px = read_dataset("stock_daily", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
    if px.empty:
        return {"status": "missing"}
    px = px[["ts_code", "trade_date", "close", "pct_chg"]].copy()
    px["close"] = _num(px["close"])
    px["pct_chg"] = _num(px["pct_chg"])

    m = px.merge(adj[["ts_code", "trade_date", "adj_factor"]], on=["ts_code", "trade_date"], how="left")
    m = m.sort_values(["ts_code", "trade_date"], kind="mergesort")
    m["adj_factor"] = m.groupby("ts_code", observed=True)["adj_factor"].ffill()
    m["close_adj"] = m["close"] * m["adj_factor"]

    g = m.groupby("ts_code", observed=True)
    m["ret20_adj"] = g["close_adj"].pct_change(20)
    m["ret20_raw"] = g["close"].pct_change(20)
    # 链乘必须在对数空间做，否则 20 个 (1+r) 连乘的浮点误差会掩盖真实差异
    factor = 1.0 + m["pct_chg"] / 100.0
    m["log_f"] = np.log(factor.where(factor > 0))
    m["ret20_pct"] = np.exp(
        m.groupby("ts_code", observed=True)["log_f"].transform(
            lambda s: s.rolling(20, min_periods=20).sum()
        )
    ) - 1.0

    diff = (m["ret20_adj"] - m["ret20_pct"]).abs()
    universe = {
        "observations": int(diff.notna().sum()),
        "max_abs_diff": float(diff.max()) if diff.notna().any() else None,
        "p999_abs_diff": float(diff.quantile(0.999)) if diff.notna().any() else None,
        "mean_abs_diff": float(diff.mean()) if diff.notna().any() else None,
    }

    ev = dividend_events(adj)
    # 样本限定为「现金分红」：2%~15% 的除权幅度。更大比例的跳变多为送转股本，
    # 也属于除权，但混进来会让「分红」这个词失真；送转由下面的全库口径一并覆盖
    material = ev[(ev["ratio"] >= MATERIAL_DIVIDEND_RATIO) & (ev["ratio"] <= 1.15)]
    pool = sorted(material["ts_code"].unique().tolist())
    rng = np.random.default_rng(seed)
    picked = sorted(rng.choice(pool, size=min(sample, len(pool)), replace=False).tolist()) if pool else []

    rows: list[dict[str, Any]] = []
    for code in picked:
        sub = m[m["ts_code"] == code]
        sub_ev = material[material["ts_code"] == code]
        if sub.empty or sub_ev.empty:
            continue
        biggest = sub_ev.loc[sub_ev["ratio"].idxmax()]
        day = str(biggest["trade_date"])
        hit = sub[sub["trade_date"] == day]
        if hit.empty:
            continue
        r = hit.iloc[0]
        rows.append({
            "ts_code": code,
            "event_date": day,
            "adj_ratio": round(float(biggest["ratio"]), 5),
            "ret20_adj": float(r["ret20_adj"]) if pd.notna(r["ret20_adj"]) else None,
            "ret20_pct_chg": float(r["ret20_pct"]) if pd.notna(r["ret20_pct"]) else None,
            "diff_adj_vs_pct_chg": float(r["ret20_adj"] - r["ret20_pct"]) if pd.notna(r["ret20_pct"]) else None,
            "ret20_unadjusted": float(r["ret20_raw"]) if pd.notna(r["ret20_raw"]) else None,
            "unadjusted_error": float(r["ret20_raw"] - r["ret20_adj"]) if pd.notna(r["ret20_raw"]) else None,
            "n_events_in_is": int(len(ev[ev["ts_code"] == code])),
        })

    # 与 stock_daily_bwd 的列级等价性（只针对样本，控制内存）
    bwd_check: dict[str, Any] = {"max_abs_diff": None, "codes": []}
    if picked:
        bwd = read_dataset("stock_daily_bwd", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
        if not bwd.empty:
            bwd = bwd[bwd["ts_code"].isin(picked)][["ts_code", "trade_date", "close_bwd"]].copy()
            bwd["close_bwd"] = _num(bwd["close_bwd"])
            cmp = m[m["ts_code"].isin(picked)][["ts_code", "trade_date", "close_adj"]].merge(
                bwd, on=["ts_code", "trade_date"], how="inner"
            )
            if not cmp.empty:
                bwd_check = {
                    "max_abs_diff": float((cmp["close_adj"] - cmp["close_bwd"]).abs().max()),
                    "rows": int(len(cmp)),
                    "codes": picked,
                }

    sample_max = max((abs(r["diff_adj_vs_pct_chg"] or 0.0) for r in rows), default=0.0)
    return {
        "status": "ok",
        "source": "stock_daily.close × stock_adj_factor",
        "equivalent_to": "stock_daily_bwd.close_bwd",
        "universe": universe,
        "sample_rows": rows,
        "sample_max_abs_diff": float(sample_max),
        "bwd_equivalence": bwd_check,
        "n_events": int(len(ev)),
        "n_stocks_with_events": int(ev["ts_code"].nunique()),
        "n_material_events": int(len(material)),
        "material_threshold": MATERIAL_DIVIDEND_RATIO,
        "seed": seed,
    }


# ---------------------------------------------------------------- 核查 ②：ETF
def audit_etf_prices(*, sample: int = SAMPLE_SIZE, seed: int = AUDIT_SEED) -> dict[str, Any]:
    """ETF 收益核查：是否乘了 ``etf_adj_factor``（抽有分红的 ETF 验证）。"""
    daily = read_dataset("etf_daily", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
    adj = read_dataset("etf_adj_factor", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
    if daily.empty or adj.empty:
        return {"status": "missing"}

    daily["close"] = _num(daily["close"])
    adj["adj_factor"] = _num(adj["adj_factor"])
    m = daily[["ts_code", "trade_date", "close", "pct_chg"]].merge(
        adj[["ts_code", "trade_date", "adj_factor"]], on=["ts_code", "trade_date"], how="left"
    )
    m = m.sort_values(["ts_code", "trade_date"], kind="mergesort")
    m["adj_factor"] = m.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
    m["close_adj"] = m["close"] * m["adj_factor"]

    adj_s = adj.sort_values(["ts_code", "trade_date"], kind="mergesort")
    prev = adj_s.groupby("ts_code", observed=True)["adj_factor"].shift()
    ev = adj_s[adj_s["adj_factor"].ne(prev) & prev.notna()].copy()
    ev["ratio"] = ev["adj_factor"] / prev[ev.index]
    ev = ev[["ts_code", "trade_date", "ratio"]].reset_index(drop=True)

    material = ev[ev["ratio"] >= MATERIAL_DIVIDEND_RATIO]

    # 优先「红利/股息」类 ETF——它们分红最频繁，是检验复权因子的最佳样本；
    # 不足 sample 只时用其余有分红的 ETF 补足（不挑结果，只按类型优先）
    div_names = _dividend_etf_codes()
    pool_div = sorted(set(material["ts_code"].unique()) & div_names)
    pool_other = sorted(set(material["ts_code"].unique()) - div_names)
    rng = np.random.default_rng(seed + 1)
    picked: list[str] = []
    for pool in (pool_div, pool_other):
        need = sample - len(picked)
        if need > 0 and pool:
            picked += sorted(rng.choice(pool, size=min(need, len(pool)), replace=False).tolist())
    picked = sorted(picked)

    rows: list[dict[str, Any]] = []
    for code in picked:
        sub = m[m["ts_code"] == code].reset_index(drop=True)
        sub_ev = material[material["ts_code"] == code]
        if sub.empty or sub_ev.empty:
            continue
        day = str(sub_ev.loc[sub_ev["ratio"].idxmax(), "trade_date"])
        pos = sub.index[sub["trade_date"] == day]
        if len(pos) == 0:
            continue
        i = int(pos[0])
        # 回看窗取 20 个交易日；若该 ETF 上市不足 20 日，用现有的全部行
        j = max(0, i - 20)
        if i - j < 5:
            continue
        p0_adj, p1_adj = float(sub.loc[j, "close_adj"]), float(sub.loc[i, "close_adj"])
        p0_raw, p1_raw = float(sub.loc[j, "close"]), float(sub.loc[i, "close"])
        if p0_adj <= 0 or p0_raw <= 0:
            continue
        r_adj = p1_adj / p0_adj - 1.0
        r_raw = p1_raw / p0_raw - 1.0
        rows.append({
            "ts_code": code,
            "name": _etf_name(code),
            "event_date": day,
            "window": f"{sub.loc[j, 'trade_date']}~{day}",
            "lookback_days": int(i - j),
            "adj_ratio": round(float(sub_ev.loc[sub_ev["ratio"].idxmax(), "ratio"]), 5),
            "ret_adj": r_adj,
            "ret_unadjusted": r_raw,
            "dividend_contribution": r_adj - r_raw,
        })

    # 解析器实际取值是否等于复权口径
    resolver_check: dict[str, Any] = {"max_abs_diff": None, "checked": 0}
    try:
        from .etf_map import EtfResolver

        res = EtfResolver().load()
        diffs = []
        for r in rows:
            got = res.return_between(r["ts_code"], r["window"].split("~")[0], r["window"].split("~")[1])
            if got is None:
                continue
            r["resolver_value"] = float(got)
            diffs.append(abs(float(got) - r["ret_adj"]))
        if diffs:
            resolver_check = {"max_abs_diff": float(max(diffs)), "checked": int(len(diffs))}
    except Exception as exc:  # noqa: BLE001 - 审计失败不应掩盖主结论
        resolver_check = {"error": str(exc), "checked": 0}

    return {
        "status": "ok",
        "source": "etf_daily.close × etf_adj_factor（EtfResolver._adj_close）",
        "rows": rows,
        "resolver_check": resolver_check,
        "n_etf_with_events": int(ev["ts_code"].nunique()),
        "n_events": int(len(ev)),
        "sample_max_abs_diff": float(max((abs(r["resolver_value"] - r["ret_adj"]) for r in rows if "resolver_value" in r), default=0.0)),
        "seed": seed + 1,
    }


# ---------------------------------------------------------------- 核查 ③：分红口径
def audit_dividend_gap() -> dict[str, Any]:
    """价格指数（不含分红）vs 全收益（含分红）的年化差，即分红拖累/顺风。"""
    idx = read_dataset("index_daily", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
    etf_daily = read_dataset("etf_daily", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
    etf_adj = read_dataset("etf_adj_factor", "normalized", start=IS_START, end=IS_END, date_col="trade_date")
    if idx.empty or etf_daily.empty or etf_adj.empty:
        return {"status": "missing"}

    idx = idx[idx["ts_code"] == "000300.SH"][["trade_date", "close"]].copy()
    idx["close"] = _num(idx["close"])
    idx = idx.dropna().sort_values("trade_date")
    if len(idx) < 200:
        return {"status": "missing_benchmark"}

    years = (pd.Timestamp(idx["trade_date"].iloc[-1]) - pd.Timestamp(idx["trade_date"].iloc[0])).days / 365.25
    bench_cagr = (float(idx["close"].iloc[-1]) / float(idx["close"].iloc[0])) ** (1 / years) - 1

    # 沪深300ETF（510300）复权后约等于沪深300全收益：差额即指数分红
    etf_adj["adj_factor"] = _num(etf_adj["adj_factor"])
    etf_daily["close"] = _num(etf_daily["close"])
    t = etf_daily[etf_daily["ts_code"] == "510300.SH"][["trade_date", "close"]].merge(
        etf_adj[etf_adj["ts_code"] == "510300.SH"][["trade_date", "adj_factor"]],
        on="trade_date", how="left",
    )
    t = t.sort_values("trade_date")
    t["adj_factor"] = _num(t["adj_factor"]).ffill().fillna(1.0)
    t["close_adj"] = t["close"] * t["adj_factor"]
    t = t.dropna(subset=["close_adj"])
    etf_cagr = None
    if len(t) > 200:
        yrs_t = (pd.Timestamp(t["trade_date"].iloc[-1]) - pd.Timestamp(t["trade_date"].iloc[0])).days / 365.25
        etf_cagr = (float(t["close_adj"].iloc[-1]) / float(t["close_adj"].iloc[0])) ** (1 / yrs_t) - 1

    gap = (etf_cagr - bench_cagr) if etf_cagr is not None else None

    # 同板块-期对照：ETF（全收益）与板指（价格指数）在同一持有窗上的年化差，
    # 这一项才是「分红口径差」在回测里的实际量级，比指数层面的 CAGR 差更贴近结论
    matched = _board_vs_etf_gap()

    return {
        "status": "ok",
        "window": f"{idx['trade_date'].iloc[0]}~{idx['trade_date'].iloc[-1]}",
        "years": round(years, 3),
        "bench_code": "000300.SH",
        "bench_caliber": "价格指数（不含分红）",
        "bench_cagr": bench_cagr,
        "proxy_code": "510300.SH",
        "proxy_caliber": "ETF 复权（全收益近似）",
        "proxy_cagr": etf_cagr,
        "annual_gap": gap,
        "matched": matched,
    }


_RESOLVER_CACHE: dict[str, Any] = {}


def _board_vs_etf_gap() -> dict[str, Any]:
    """W-buffer 板块-期上，ETF 复权收益 − 板指价格收益（年化）。"""
    try:
        from .backtest import _board_ret
        from .etf_map import EtfResolver
        from .p7_engine import load_selections

        if "r" not in _RESOLVER_CACHE:
            _RESOLVER_CACHE["r"] = EtfResolver().load()
        resolver = _RESOLVER_CACHE["r"]

        from ..db.lake import read_dataset as _rd

        trend = _rd("board_trend", "research", date_col="trade_date")
        if trend.empty:
            return {"status": "missing_board_trend"}
        close = trend.pivot_table(index="trade_date", columns="board_id", values="close").sort_index()

        class _Ctx:  # 只给 _board_ret 用的最小上下文（它只读 board_close）
            board_close = close
            board_ret = close.pct_change()

        diffs: list[float] = []
        for seg in ("IS",):
            sel = load_selections(seg)
            for rec in sel.itertuples(index=False):
                t, t_next = str(rec.rebalance_date), str(rec.next_date)
                for b in rec.board_list:
                    res = resolver.resolve(b, "csi", t)
                    if res.etf_code is None:
                        continue
                    r_etf = resolver.return_between(res.etf_code, t, t_next)
                    r_board = _board_ret(_Ctx(), b, t, t_next)
                    if r_etf is None or r_board is None:
                        continue
                    diffs.append(float(r_etf) - float(r_board))
        if not diffs:
            return {"status": "no_pairs"}
        arr = np.array(diffs)
        return {
            "status": "ok",
            "pairs": int(len(arr)),
            "mean_per_period": float(arr.mean()),
            "annualized": float(arr.mean() * 52.0),
            "positive_share": float((arr > 0).mean()),
        }
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "error": str(exc)}


# ---------------------------------------------------------------- 角色特征口径核验
def _role_features_window(day: str, codes: list[str], calendar: list[str], *, adjusted: bool) -> pd.DataFrame:
    """按 ``_price_features`` 的同一窗口口径复算（可切换复权/未复权），用于独立核验。

    不能直接用「整段日历滚动 pct_change(20)」来对：板块日历窗与个股自身行数在
    停牌股上并不等价，那样比出来的差异是算法差异，不是口径差异。
    """
    from .roles import LOOKBACK_DAYS

    if day not in calendar:
        return pd.DataFrame(columns=["ts_code", "ret20"])
    i = calendar.index(day)
    start = calendar[max(0, i - LOOKBACK_DAYS)]
    px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
    if px.empty:
        return pd.DataFrame(columns=["ts_code", "ret20"])
    px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close"]].copy()
    px["close"] = _num(px["close"])
    if adjusted:
        adj = read_dataset("stock_adj_factor", "normalized", start=start, end=day, date_col="trade_date")
        adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
        adj["adj_factor"] = _num(adj["adj_factor"])
        px = px.merge(adj, on=["ts_code", "trade_date"], how="left")
        px = px.sort_values(["ts_code", "trade_date"], kind="mergesort")
        px["adj_factor"] = px.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
        px["px"] = px["close"] * px["adj_factor"]
    else:
        px["px"] = px["close"]
    g = px.groupby("ts_code", observed=True)
    px["ret20"] = px["px"] / g["px"].transform("first") - 1.0
    out = px[px["trade_date"] == day][["ts_code", "ret20"]]
    return out.drop_duplicates("ts_code")


def audit_role_feature_caliber(*, sample: int = 20, seed: int = 20261126) -> dict[str, Any]:
    """核验角色特征（ret20）取的是复权价。

    做法：从落盘快照里抽 ``sample`` 个板块日，用**同一窗口口径**分别按复权与未复权
    独立复算，再与落库值比对：

    * 与复权复算的差应只剩浮点噪声（否则改动没落地）；
    * 与未复权复算的差应明显非零（否则说明并没有真的换成复权）。
    """
    import numpy as np

    from .backtest import BtContext
    from .roles import _price_features

    snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
    if snap.empty:
        return {"status": "missing_snapshot"}

    ctx = BtContext.build(with_etf=False)
    calendar = ctx.dates
    keys = snap.groupby(["trade_date", "board_id"], observed=True).size().reset_index(name="n")
    keys = keys[keys["n"] >= 5]
    if keys.empty:
        return {"status": "no_sample"}
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(keys), size=min(sample, len(keys)), replace=False)
    picked = keys.iloc[sorted(idx)]

    d_adj: list[float] = []
    d_raw: list[float] = []
    checked = 0
    for row in picked.itertuples(index=False):
        day, board = str(row.trade_date), str(row.board_id)
        stored = snap[(snap["trade_date"] == day) & (snap["board_id"] == board)]
        codes = sorted(stored["ts_code"].tolist())
        got_adj = _price_features(day, codes, calendar).set_index("ts_code")
        got_raw = _role_features_window(day, codes, calendar, adjusted=False).set_index("ts_code")
        if got_adj.empty:
            continue
        s_idx = stored.set_index("ts_code")
        for code in codes:
            if code not in got_adj.index or code not in got_raw.index or code not in s_idx.index:
                continue
            base = float(s_idx.loc[code, "ret20"])
            if not np.isfinite(base):
                continue
            d_adj.append(abs(base - float(got_adj.loc[code, "ret20"])))
            d_raw.append(abs(base - float(got_raw.loc[code, "ret20"])))
            checked += 1

    if not checked:
        return {"status": "no_overlap"}
    return {
        "status": "ok",
        "implementation": "stock_daily.close × stock_adj_factor",
        "sampled_board_days": int(len(picked)),
        "rows": checked,
        "max_abs_diff_vs_adjusted": float(max(d_adj)),
        "mean_abs_diff_vs_adjusted": float(np.mean(d_adj)),
        "mean_abs_diff_vs_unadjusted": float(np.mean(d_raw)),
        "uses_adjusted": bool(max(d_adj) < 1e-9 and float(np.mean(d_raw)) > 1e-4),
        "seed": seed,
        "note": "抽样板块日上按同一窗口口径复算；与复权一致且与未复权明显不同，才判定口径已生效",
    }


# ---------------------------------------------------------------- 消费者枚举（P8 新增）
def audit_consumers() -> dict[str, Any]:
    """枚举全部消费复权价的模块，逐个断言它读的是复权序列。

    只做「运行时数值断言 + 源码关键行断言」两层，不依赖人工记忆：
    新增模块若绕过复权取价，这里会多出一行未覆盖，或断言直接失败。
    """
    import inspect

    rows: list[dict[str, Any]] = []

    def _add(module: str, point: str, check: str, ok: bool, detail: Any = None) -> None:
        rows.append({"module": module, "consumer": point, "assertion": check,
                     "ok": bool(ok), "detail": detail})

    # 1) 个股执行引擎：close_adj = close × adj_factor
    try:
        from .p7_engine import _c_close, _load_market_panel, compile_panel

        px = read_dataset("stock_daily", "normalized", start="2024-06-03", end="2024-06-28", date_col="trade_date")
        adj = read_dataset("stock_adj_factor", "normalized", start="2024-06-03", end="2024-06-28", date_col="trade_date")
        codes = sorted(px["ts_code"].unique())[:5]
        panel = _load_market_panel(codes, "2024-06-03", "2024-06-28")
        comp = compile_panel(panel)
        day = "2024-06-28"
        diffs = []
        for code in codes:
            got = _c_close(comp, code, day)
            sub = px[(px["ts_code"] == code) & (px["trade_date"] == day)]
            fac = adj[(adj["ts_code"] == code) & (adj["trade_date"] == day)]
            if sub.empty or fac.empty or got is None:
                continue
            expect = float(_num(sub["close"]).iloc[0]) * float(_num(fac["adj_factor"]).iloc[0])
            diffs.append(abs(got - expect) / expect)
        _add("p7_engine", "个股持有期收益/估值（_c_close）", "close_adj == close × adj_factor",
             bool(diffs) and max(diffs) < 1e-9, f"max_rel_diff={max(diffs):.2e}" if diffs else "无样本")
        src = inspect.getsource(__import__("app.research.p7_engine", fromlist=["x"]))
        _add("p7_engine", "源码", "包含 adj_factor 合并与 close_adj 计算",
             "adj_factor" in src and "close_adj" in src)
    except Exception as exc:  # noqa: BLE001
        _add("p7_engine", "运行时断言", "执行失败", False, str(exc))

    # 2) ETF 解析器：收益走复权序列
    try:
        from .etf_map import EtfResolver

        res = EtfResolver().load()
        daily = read_dataset("etf_daily", "normalized", start="2021-01-04", end="2021-01-18", date_col="trade_date")
        adj = read_dataset("etf_adj_factor", "normalized", start="2021-01-04", end="2021-01-18", date_col="trade_date")
        code, d0, d1 = "510880.SH", "2021-01-04", "2021-01-18"
        sub = daily[daily["ts_code"] == code]
        fac = adj[adj["ts_code"] == code]
        ok = False
        detail = "样本缺失"
        if not sub.empty and not fac.empty:
            a0 = float(_num(fac.loc[fac["trade_date"] == d0, "adj_factor"]).iloc[0])
            a1 = float(_num(fac.loc[fac["trade_date"] == d1, "adj_factor"]).iloc[0])
            c0 = float(_num(sub.loc[sub["trade_date"] == d0, "close"]).iloc[0])
            c1 = float(_num(sub.loc[sub["trade_date"] == d1, "close"]).iloc[0])
            expect_adj = (c1 * a1) / (c0 * a0) - 1.0
            expect_raw = c1 / c0 - 1.0
            got = res.return_between(code, d0, d1)
            ok = got is not None and abs(float(got) - expect_adj) < 1e-9 and abs(expect_adj - expect_raw) > 1e-4
            detail = f"resolver={got:.6f} adj={expect_adj:.6f} raw={expect_raw:.6f}"
        _add("etf_map", "ETF 载体收益（return_between）", "等于复权收益且不等于未复权收益", ok, detail)
        _add("etf_map", "源码", "包含 etf_adj_factor 合并",
             "adj_factor" in inspect.getsource(__import__("app.research.etf_map", fromlist=["x"])))
    except Exception as exc:  # noqa: BLE001
        _add("etf_map", "运行时断言", "执行失败", False, str(exc))

    # 3) 角色特征：新口径必须与复权一致
    try:
        from .roles import LOOKBACK_DAYS, _price_features
        from .backtest import BtContext

        ctx = BtContext.build(with_etf=False)
        day = "2024-06-28"
        codes = ["600519.SH", "000001.SZ", "600036.SH"]
        got = _price_features(day, codes, ctx.dates).set_index("ts_code")
        i = ctx.dates.index(day)
        start = ctx.dates[max(0, i - LOOKBACK_DAYS)]
        px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
        adj = read_dataset("stock_adj_factor", "normalized", start="2024-05-01", end=day, date_col="trade_date")
        px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close"]].copy()
        px["close"] = _num(px["close"])
        adj["adj_factor"] = _num(adj["adj_factor"])
        m = px.merge(adj, on=["ts_code", "trade_date"], how="left").sort_values(["ts_code", "trade_date"])
        m["adj_factor"] = m.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
        m["close_adj"] = m["close"] * m["adj_factor"]
        w = m[m["trade_date"] >= start]
        g = w.groupby("ts_code", observed=True)
        expect = (w["close_adj"] / g["close_adj"].transform("first") - 1.0)
        expect = expect[w["trade_date"] == day].groupby(w["ts_code"]).first()
        diffs = [abs(float(got.loc[c, "ret20"]) - float(expect[c])) for c in codes if c in got.index]
        _add("roles", "角色特征 ret20（_price_features）", "与复权口径独立重算一致",
             bool(diffs) and max(diffs) < 1e-9, f"max_abs_diff={max(diffs):.2e}" if diffs else "无样本")
    except Exception as exc:  # noqa: BLE001
        _add("roles", "运行时断言", "执行失败", False, str(exc))

    # 4) 前端展示价：动态前复权
    try:
        from ..p8.snapshot import _forward_close

        day = "2024-06-28"
        codes = ["600519.SH", "000001.SZ"]
        got = _forward_close(day, codes).set_index("ts_code")
        adj = read_dataset("stock_adj_factor", "normalized", date_col="trade_date")
        adj["adj_factor"] = _num(adj["adj_factor"])
        latest = (adj.dropna(subset=["adj_factor"]).sort_values("trade_date")
                  .groupby("ts_code", observed=True).tail(1).set_index("ts_code")["adj_factor"])
        today = adj[adj["trade_date"] == day].set_index("ts_code")["adj_factor"]
        diffs = []
        for code in codes:
            if code not in got.index or code not in latest.index or code not in today.index:
                continue
            expect = float(got.loc[code, "close"]) * float(today[code]) / float(latest[code])
            diffs.append(abs(float(got.loc[code, "close_fwd"]) - expect) / expect)
        _add("p8.snapshot", "展示价 v_close_fwd", "close × adj_t / adj_latest",
             bool(diffs) and max(diffs) < 1e-9, f"max_rel_diff={max(diffs):.2e}" if diffs else "无样本")
    except Exception as exc:  # noqa: BLE001
        _add("p8.snapshot", "运行时断言", "执行失败", False, str(exc))

    # 5) 板指与基准：必须是价格指数（不做复权，避免与个股口径混淆）
    try:
        from .backtest import _board_ret

        trend = read_dataset("board_trend", "research", date_col="trade_date")
        close = trend.pivot_table(index="trade_date", columns="board_id", values="close").sort_index()

        class _Ctx:
            board_close = close
            board_ret = close.pct_change(fill_method=None)

        board = str(close.columns[0])
        d0, d1 = close.index[-2], close.index[-1]
        got = _board_ret(_Ctx(), board, str(d0), str(d1))
        expect = float(close.at[d1, board]) / float(close.at[d0, board]) - 1.0
        _add("backtest", "板块持有期收益（_board_ret）", "等于板指收盘比（价格指数，不复权）",
             abs(got - expect) < 1e-12, f"diff={abs(got - expect):.2e}")
    except Exception as exc:  # noqa: BLE001
        _add("backtest", "运行时断言", "执行失败", False, str(exc))

    # 6) P8.5 区间账本回填：板块用价格指数、ETF 用全收益（不得混用）
    try:
        from ..p8.zone_shadow import _forward_returns

        d0, t1 = "2024-05-06", "2024-06-04"
        trend = read_dataset("board_trend", "research", date_col="trade_date")
        tb = trend[trend["board_id"] == "csi:000820.CSI"].sort_values("trade_date")
        tb = tb[["trade_date", "close"]].copy()
        tb["trade_date"] = tb["trade_date"].astype(str)
        tb["px"] = _num(tb["close"])
        got_b = _forward_returns(tb, d0, t1)
        d = tb.set_index("trade_date")["px"]
        expect_b = float(d.loc[t1]) / float(d.loc[d0]) - 1.0
        _add("p8.zone_shadow", "板块前向收益（board_fwd_*）",
             "等于 board_trend.close 比值（价格指数，不复权）",
             got_b is not None and abs(got_b - expect_b) < 1e-12,
             f"got={got_b:.6f} expect={expect_b:.6f}")

        # 用一只常年分红的红利 ETF + 长窗口：短窗内复权因子可能不变，
        # 那样「复权 vs 未复权」比不出差异，断言就会变成假阴性
        code, ed0, et1 = "510880.SH", "2020-01-02", "2024-06-28"
        daily = read_dataset("etf_daily", "normalized", start=ed0, end=et1, date_col="trade_date")
        adjf = read_dataset("etf_adj_factor", "normalized", start=ed0, end=et1, date_col="trade_date")
        sub = daily[daily["ts_code"] == code][["trade_date", "close"]].copy()
        if not sub.empty and not adjf.empty:
            sub["trade_date"] = sub["trade_date"].astype(str)
            a = adjf[adjf["ts_code"] == code][["trade_date", "adj_factor"]].copy()
            a["trade_date"] = a["trade_date"].astype(str)
            sub = sub.merge(a, on="trade_date", how="left")
            sub["close"] = _num(sub["close"])
            sub["adj_factor"] = _num(sub["adj_factor"]).fillna(1.0)
            sub["px"] = sub["close"] * sub["adj_factor"]
            got_e = _forward_returns(sub, ed0, et1)
            raw = sub.copy()
            raw["px"] = raw["close"]
            raw_ret = _forward_returns(raw, ed0, et1)
            d_adj = sub.set_index("trade_date")
            expect_e = (float(d_adj.loc[et1, "close"]) * float(d_adj.loc[et1, "adj_factor"])
                        / (float(d_adj.loc[ed0, "close"]) * float(d_adj.loc[ed0, "adj_factor"])) - 1.0)
            ok = (got_e is not None and abs(got_e - expect_e) < 1e-12
                  and raw_ret is not None and abs(got_e - raw_ret) > 1e-6)
            _add("p8.zone_shadow", "ETF 前向收益（etf_fwd_*）",
                 "等于 etf_close × etf_adj_factor 比值，且不等于未复权收益",
                 ok, f"adj={got_e:.6f} raw={raw_ret:.6f}" if got_e is not None and raw_ret is not None else "无样本")
        else:
            _add("p8.zone_shadow", "ETF 前向收益（etf_fwd_*）", "样本缺失", False, f"无 {code} 数据")
    except Exception as exc:  # noqa: BLE001
        _add("p8.zone_shadow", "运行时断言", "执行失败", False, str(exc))

    # 7) P8.5 驾驶舱：leader 近 5 日收益必须走复权价
    try:
        from ..p8.cockpit import _leader_ret5, load_snapshot
        from ..p8.cockpit import anchor_date as ck_anchor
        from ..research.backtest import BtContext
        from ..research.roles import build_role_snapshot

        snap = load_snapshot()
        day = str(snap["trade_date"].iloc[0]) if not snap.empty else ck_anchor()
        cand = snap[snap["leader_n"].fillna(0) >= 5].head(1) if not snap.empty else pd.DataFrame()
        if cand.empty:
            _add("p8.cockpit", "leader 近 5 日收益", "无可用样本", False, "没有 leader_n>=5 的板块")
        else:
            board = str(cand["board_id"].iloc[0])
            got = cand["leader_ret5"].iloc[0]

            ctx = BtContext.build(with_etf=False)
            sel = pd.DataFrame([{"rebalance_date": day, "next_date": day, "board_list": [board]}])
            roles = build_role_snapshot(sel, calendar=ctx.dates)
            lead = roles[roles["is_leader"].fillna(False).astype(bool)]
            codes = set(lead["ts_code"].astype(str))
            start = (pd.Timestamp(day) - pd.Timedelta(days=40)).strftime("%Y-%m-%d")
            px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
            ad = read_dataset("stock_adj_factor", "normalized", start=start, end=day, date_col="trade_date")
            px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close"]].copy()
            px["close"] = _num(px["close"])
            ad = ad[ad["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
            ad["adj_factor"] = _num(ad["adj_factor"])
            m = px.merge(ad, on=["ts_code", "trade_date"], how="left").sort_values(["ts_code", "trade_date"])
            m["adj_factor"] = m.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
            m["px_adj"] = m["close"] * m["adj_factor"]
            m["px_raw"] = m["close"]

            def _med(col: str) -> float | None:
                vals = []
                for _c, g in m.groupby("ts_code", observed=True):
                    t = g.tail(6)
                    if len(t) == 6 and float(t[col].iloc[0]) > 0:
                        vals.append(float(t[col].iloc[-1]) / float(t[col].iloc[0]) - 1.0)
                return float(np.median(vals)) if vals else None

            e_adj, e_raw = _med("px_adj"), _med("px_raw")
            import inspect as _inspect

            src_ok = "adj_factor" in _inspect.getsource(__import__("app.p8.cockpit", fromlist=["x"]))
            # 5 日窗口内多数标的没有除权，复权与未复权会碰巧相等，因此这里断言
            # 「等于复权口径」+「源码里确实合并了 adj_factor」；「与未复权不同」
            # 由 roles / p8.zone_shadow 两项用长窗口证明，不在短窗上强求
            ok = (got is not None and e_adj is not None and abs(float(got) - e_adj) < 1e-9 and src_ok)
            _add("p8.cockpit", f"leader 近 5 日收益（{board}）",
                 "等于复权口径中位数（源码合并 adj_factor）", ok,
                 f"snapshot={float(got):.6f} adj={e_adj:.6f} raw={e_raw:.6f}"
                 if got is not None and e_adj is not None and e_raw is not None else "无样本")
    except Exception as exc:  # noqa: BLE001
        _add("p8.cockpit", "运行时断言", "执行失败", False, str(exc))

    return {
        "status": "ok",
        "rows": rows,
        "checked": len(rows),
        "all_ok": all(r["ok"] for r in rows),
        "modules": sorted({r["module"] for r in rows}),
    }


# ---------------------------------------------------------------- 汇总
def run_price_audit(*, persist: bool = True) -> dict[str, Any]:
    stock = audit_stock_prices()
    etf = audit_etf_prices()
    gap = audit_dividend_gap()
    role = audit_role_feature_caliber()
    consumers = audit_consumers()
    out = {
        "status": "ok",
        "price_sets": list(PRICE_SETS),
        "stock": stock,
        "etf": etf,
        "dividend_gap": gap,
        "role_features": role,
        "consumers": consumers,
    }
    if persist:
        path = layer_dir("findings") / "p7_price_audit.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return out
