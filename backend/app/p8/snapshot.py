"""P8 只读展示快照（Layer 3.5）——把既有研究产物整理成「当前时点」的展示表。

设计原则：

* **不新增任何指标定义**：强弱/拥挤/估值分位全部由既有落盘列做横截面秩变换；
* **不改任何已注册规则**：角色标签直接复用 ``roles.build_role_snapshot``（P7 冻结口径）；
* **只写新表**：结果落 ``data/research/p8_*``，绝不回写 Layer 1~5 的任何既有表；
* **锚定单一交易日**：每张表都是 as-of 快照，``trade_date`` 即锚点日，便于新鲜度校验。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..db.lake import read_dataset, replace_year_partition, upsert_year_partition
from ..core.timeutil import now_utc_iso
from .discipline import etf_gap_hint

logger = get_logger(__name__)

BOARD_DATASET = "p8_board_rank"
ETF_DATASET = "p8_etf_rank"
STOCK_DATASET = "p8_stock_rank"
META_DATASET = "p8_dashboard_meta"

# 档位定义（与 P6/P7 一致，不新增）
LEVELS = ("L1", "L2")
CALIBERS = ("csi_exact", "sw_upper_bound")

# ETF 实现成本：不再写死。旧值 0.011 是「用 2026 年存活名单回看历史」得到的，
# 11-30 修复幸存者偏差后真实缺口是 3.43pp/年（含 15.35% 板块-期无 ETF 只能持现金）。
# 直接读 P7 载体对比表，缺表时留空，不拿旧数字顶上。


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _pct_rank(df: pd.DataFrame, col: str, by: list[str]) -> pd.Series:
    """横截面分位（0~100）。只在同一口径同一层级内比较，绝不跨口径混算。"""
    if col not in df.columns:
        return pd.Series(np.nan, index=df.index)
    return df.groupby(by, observed=True)[col].rank(pct=True) * 100.0


def anchor_date() -> str:
    """锚点日 = 最近一个**数据完整**的交易日。

    不能直接取 max(trade_date)：收盘后 sw_daily 常常还没发布当天数据，
    板块表这时只有十几个板块。展示层若认这种日子，会得出残缺结论。
    """
    from .rules import latest_complete_day

    day, meta = latest_complete_day()
    if not day:
        raise RuntimeError("board_trend 为空，无法确定锚点日")
    if meta.get("partial_day_skipped"):
        logger.warning(
            "跳过不完整交易日 %s（仅 %s 个板块），锚点回退到 %s",
            meta.get("latest_raw"), meta.get("latest_raw_boards"), day,
        )
    return day


# ---------------------------------------------------------------- ETF 映射
def _load_etf_map() -> pd.DataFrame:
    """读 etf_board_map 并**只保留最新一期**。

    它是「每日一份 as-of 快照」，``refresh_findings`` 每跑一次就多一期。
    不做去重直接按 board_id 合并，会让每个板块变成多行（历史上实测 175 → 350）。
    ``cockpit.py`` 一直是这么处理的，这里补齐。
    """
    emap = read_dataset("etf_board_map", "findings")
    if emap.empty:
        return emap
    if "as_of_date" in emap.columns:
        emap = emap.sort_values("as_of_date").drop_duplicates("board_id", keep="last")
    else:
        emap = emap.drop_duplicates("board_id", keep="last")
    return emap.reset_index(drop=True)


# ---------------------------------------------------------------- 板块榜
def build_board_rank(day: str) -> pd.DataFrame:
    trend = read_dataset("board_trend", "research", start=day, end=day, date_col="trade_date")
    comp = read_dataset("composite", "findings", start=day, end=day, date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", start=day, end=day, date_col="trade_date")
    dim = read_dataset("board_dimension", "research", start=day, end=day, date_col="trade_date")
    emap = _load_etf_map()
    if trend.empty or comp.empty:
        return pd.DataFrame()

    base = comp[["board_id", "caliber", "level", "board_name", "composite_pct"]].copy()
    base["strength_pct"] = _num(base["composite_pct"]) * 100.0

    t = trend[["board_id", "ret20", "ret60", "drawdown60", "amount", "amount_pct20", "close"]].copy()
    for c in ("ret20", "ret60", "drawdown60", "amount", "amount_pct20", "close"):
        t[c] = _num(t[c])
    base = base.merge(t, on="board_id", how="left")

    b = breadth[["board_id", "up_ratio", "above_ma20_ratio", "valid_member_count"]].copy()
    b["up_ratio"] = _num(b["up_ratio"])
    b["above_ma20_ratio"] = _num(b["above_ma20_ratio"])
    base = base.merge(b, on="board_id", how="left")

    d = dim[["board_id", "pb_med", "ep_med", "turn_med", "amt_share", "q_pb", "q_ep",
             "q_turn", "q_amt_share"]].copy()
    for c in ("pb_med", "ep_med", "turn_med", "amt_share", "q_pb", "q_ep", "q_turn", "q_amt_share"):
        d[c] = _num(d[c])
    base = base.merge(d, on="board_id", how="left")

    # 横截面分位：组内 = (caliber, level)，同层可比
    by = ["caliber", "level"]
    base["trend20_pct"] = _pct_rank(base, "ret20", by)
    base["trend60_pct"] = _pct_rank(base, "ret60", by)
    base["breadth_pct"] = _pct_rank(base, "up_ratio", by)
    base["crowding_pct"] = _pct_rank(base, "amt_share", by)
    base["turn_pct"] = _pct_rank(base, "turn_med", by)
    # 估值：PB 越高越贵，分位越高越贵（P6 口径：pb 为主、ep 为辅）
    base["valuation_pct"] = _pct_rank(base, "pb_med", by)
    base["ep_pct"] = _pct_rank(base, "ep_med", by)

    if not emap.empty:
        e = emap[["board_id", "etf_code", "etf_name", "status", "overlap", "amount_ma20", "listed_days"]]
        base = base.merge(e, on="board_id", how="left")
    base["executable"] = base.get("status", pd.Series("", index=base.index)).fillna("") == "ok"
    base["etf_code"] = base.get("etf_code")
    # 现金空位：该板块当期没有可执行 ETF 时，这一格只能持现金
    base["cash_slot_share"] = np.where(base["executable"], 0.0, 1.0)

    base["trade_date"] = day
    keep = [
        "trade_date", "board_id", "caliber", "level", "board_name",
        "strength_pct", "trend20_pct", "trend60_pct", "breadth_pct",
        "crowding_pct", "turn_pct", "valuation_pct", "ep_pct",
        "ret20", "ret60", "drawdown60", "amount_pct20",
        "up_ratio", "above_ma20_ratio", "valid_member_count",
        "pb_med", "ep_med", "turn_med", "amt_share",
        "etf_code", "etf_name", "executable", "cash_slot_share",
        "overlap", "amount_ma20", "listed_days",
    ]
    out = base[[c for c in keep if c in base.columns]].copy()
    return out


# ---------------------------------------------------------------- W-buffer 状态
def attach_pool_status(board: pd.DataFrame, day: str) -> pd.DataFrame:
    """给板块榜挂上 W-buffer 的区间状态、排名与连续在池周数（纯读 p6 明细）。"""
    from .rules import pool_status

    return pool_status(board, day)


def compute_etf_premium(
    close_day: float,
    unit_nav: float,
    nav_date: str,
    day: str,
    *,
    adj_day: float | None = None,
    adj_nav: float | None = None,
) -> float | None:
    """计算 ETF 折溢价，并对「净值滞后 + 期间除权/拆分」做复权因子对齐保护。

    若 ``nav_date != day`` 且期间复权因子跳变，将旧净值折算到当日除权口径
    ``unit_nav * (adj_nav / adj_day)``；若缺失复权因子无法对齐，返回 ``None`` 避免误报极端折溢价。
    """
    if not np.isfinite(close_day) or not np.isfinite(unit_nav) or close_day <= 0 or unit_nav <= 0:
        return None
    eff_nav = float(unit_nav)
    if str(nav_date) != str(day):
        if (
            adj_day is not None and adj_nav is not None
            and np.isfinite(adj_day) and np.isfinite(adj_nav)
            and adj_day > 0 and adj_nav > 0
        ):
            if abs(adj_day / adj_nav - 1.0) > 1e-4:
                eff_nav = eff_nav * (float(adj_nav) / float(adj_day))
        else:
            return None
    return float(close_day) / eff_nav - 1.0


# ---------------------------------------------------------------- ETF 榜
def build_etf_rank(board: pd.DataFrame, day: str) -> pd.DataFrame:
    emap = _load_etf_map()
    if emap.empty:
        return pd.DataFrame()
    emap = emap[emap["etf_code"].notna()].copy()

    daily = read_dataset("etf_daily", "normalized", start="2026-01-01", end=day, date_col="trade_date")
    if daily.empty:
        # 数据末日较早时，退回到全量读取再裁剪
        daily = read_dataset("etf_daily", "normalized", date_col="trade_date")
    adj = read_dataset("etf_adj_factor", "normalized", start="2026-01-01", end=day, date_col="trade_date")
    if adj.empty:
        adj = read_dataset("etf_adj_factor", "normalized", date_col="trade_date")

    codes = set(emap["etf_code"].astype(str))
    daily = daily[daily["ts_code"].isin(codes)][["ts_code", "trade_date", "close", "amount"]].copy()
    adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
    for c in ("close", "amount"):
        daily[c] = _num(daily[c])
    adj["adj_factor"] = _num(adj["adj_factor"])

    m = daily.merge(adj, on=["ts_code", "trade_date"], how="left").sort_values(["ts_code", "trade_date"])
    m["adj_factor"] = m.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
    m["close_adj"] = m["close"] * m["adj_factor"]
    m["ret20"] = m.groupby("ts_code", observed=True)["close_adj"].pct_change(20, fill_method=None)
    m["ret60"] = m.groupby("ts_code", observed=True)["close_adj"].pct_change(60, fill_method=None)
    m["peak20"] = m.groupby("ts_code", observed=True)["close_adj"].transform(
        lambda s: s.rolling(21, min_periods=1).max()
    )
    m["dd20"] = 1.0 - m["close_adj"] / m["peak20"]
    m["amt20"] = m.groupby("ts_code", observed=True)["amount"].transform(
        lambda s: s.rolling(20, min_periods=1).mean()
    )
    latest = m[m["trade_date"] == day].drop_duplicates("ts_code")

    # 折溢价：最新单位净值 vs 收盘价（净值滞后且期间除权/拆分时按复权因子折算，防止误报红牌）
    nav = read_dataset("etf_nav", "normalized", start="2026-01-01", end=day, date_col="nav_date")
    if nav.empty:
        nav = read_dataset("etf_nav", "normalized", date_col="nav_date")
    premium: dict[str, float | None] = {}
    if not nav.empty and "unit_nav" in nav.columns:
        nav = nav[nav["ts_code"].isin(codes)].copy()
        nav["unit_nav"] = _num(nav["unit_nav"])
        nav["nav_date"] = nav["nav_date"].astype(str)
        nav = nav[nav["nav_date"] <= day].dropna(subset=["unit_nav"]).sort_values("nav_date")
        last_nav = nav.groupby("ts_code", observed=True).tail(1).set_index("ts_code")
        adj_lookup = {
            (str(c), str(d)): float(a)
            for c, d, a in zip(m["ts_code"], m["trade_date"].astype(str), m["adj_factor"])
            if pd.notna(a)
        }
        latest_idx = latest.set_index("ts_code")
        for code, row in last_nav.iterrows():
            if code not in latest_idx.index:
                continue
            px_val = float(latest_idx.at[code, "close"])
            nd = str(row["nav_date"])
            prem = compute_etf_premium(
                px_val,
                float(row["unit_nav"]),
                nd,
                day,
                adj_day=adj_lookup.get((str(code), day)),
                adj_nav=adj_lookup.get((str(code), nd)),
            )
            if prem is not None:
                premium[str(code)] = prem

    # 对板指偏离：ETF 复权收益 − 所属板块指数收益的 60 日标准差（年化）。
    # 注意它**不是**跟踪误差：ETF 跟踪的是它自己的标的指数，与板块口径指数并非同一个，
    # 因此这个数里同时包含「成分差异」和「折溢价波动」，只能说明「偏离板指有多剧烈」。
    te = _board_deviation(emap, m, day)

    out = emap[["board_id", "board_name", "caliber", "level", "etf_code", "etf_name",
                "status", "overlap", "amount_ma20", "listed_days"]].copy()
    out = out.merge(latest[["ts_code", "ret20", "ret60", "dd20", "amt20", "close"]],
                    left_on="etf_code", right_on="ts_code", how="left")
    out["premium"] = out["etf_code"].map(premium)
    out["board_deviation"] = [
        te.get((str(c), str(b))) for c, b in zip(out["etf_code"], out["board_id"])
    ]
    out["executable"] = out["status"].fillna("") == "ok"
    gap = etf_gap_hint()
    out["cost_hint_annual"] = gap if gap is not None else np.nan
    # 同一只 ETF 可能同时映射到多个板块：行键必须带上 board_id，
    # 否则按 (trade_date, etf_code) 落库会把 176 行去重成 25 行
    out["etf_board_key"] = out["etf_code"].astype(str) + "@" + out["board_id"].astype(str)

    if not board.empty:
        out = out.merge(
            board[["board_id", "strength_pct", "trend20_pct", "valuation_pct", "crowding_pct"]],
            on="board_id", how="left",
        )
    out["trade_date"] = day
    return out


def _board_deviation(emap: pd.DataFrame, etf: pd.DataFrame, day: str) -> dict[tuple[str, str], float]:
    """ETF 与板指的日收益差标准差（年化），口径见模块注释：不是跟踪误差。"""
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    if trend.empty:
        return {}
    close = trend.pivot_table(index="trade_date", columns="board_id", values="close").sort_index()
    rets = close.pct_change(fill_method=None)
    idx = rets.index.tolist()
    if day not in idx:
        return {}
    i = idx.index(day)
    start = idx[max(0, i - 60)]
    out: dict[tuple[str, str], float] = {}
    for row in emap.itertuples(index=False):
        code, board = str(row.etf_code), str(row.board_id)
        if board not in rets.columns:
            continue
        sub = etf[etf["ts_code"] == code]
        if sub.empty:
            continue
        e = sub.set_index("trade_date")["close_adj"].pct_change(fill_method=None)
        both = pd.concat([e.rename("etf"), rets[board].rename("board")], axis=1,
                         join="inner").loc[start:day].dropna()
        if len(both) < 20:
            continue
        out[(code, board)] = float((both["etf"] - both["board"]).std() * np.sqrt(252))
    return out


# ---------------------------------------------------------------- 个股榜
def build_stock_rank(day: str) -> pd.DataFrame:
    """全板块成分股的当前状态快照。

    角色标签**直接复用 P7 冻结实现**（``build_role_snapshot``），不另写一套规则，
    因此看板与 P7 报告中的角色定义逐字一致。
    """
    from ..research.backtest import BtContext
    from ..research.roles import build_role_snapshot

    comp = read_dataset("composite", "findings", start=day, end=day, date_col="trade_date")
    if comp.empty:
        return pd.DataFrame()
    boards = sorted(comp["board_id"].astype(str).unique().tolist())

    ctx = BtContext.build(with_etf=False)
    selections = pd.DataFrame({"rebalance_date": [day], "selected": [",".join(boards)]})
    roles = build_role_snapshot(selections, calendar=ctx.dates)
    if roles.empty:
        return pd.DataFrame()

    codes = sorted(roles["ts_code"].unique().tolist())
    basic = read_dataset("stock_daily_basic", "normalized", start=day, end=day, date_col="trade_date")
    basic = basic[basic["ts_code"].isin(codes)][["ts_code", "pb", "pe_ttm", "dv_ratio", "total_mv", "turnover_rate"]].copy()
    for c in ("pb", "pe_ttm", "dv_ratio", "total_mv", "turnover_rate"):
        if c in basic.columns:
            basic[c] = _num(basic[c])
    # EP = 盈利收益率 = 1 / PE_TTM。曾误写成 1/PB（B/P），导致个股榜 ep_pct 与 pb_pct
    # 完全负共线、重资产亏损股反而拿到最高「EP 分位」。板块层的 ep_med 走 dimensions，
    # 一直是正确口径，这里只需修个股榜。
    if "pe_ttm" in basic.columns:
        basic["ep"] = np.where(basic["pe_ttm"] > 0, 1.0 / basic["pe_ttm"], np.nan)
    else:
        basic["ep"] = np.nan

    name = read_dataset("stock_basic", "normalized", date_col="list_date")
    names = {}
    if not name.empty and "name" in name.columns:
        names = dict(zip(name["ts_code"], name["name"]))

    fwd = _forward_close(day, codes)
    out = roles.copy()
    out = out.merge(basic, on="ts_code", how="left").merge(fwd, on="ts_code", how="left")
    out["name"] = out["ts_code"].map(names)
    # 展示价：动态前复权（最新价 = 真实价），与回测后复权口径分离
    out["price"] = out.get("close")
    out["v_close_fwd"] = out.get("close_fwd")

    by = ["board_id"]
    out["pb_pct"] = _pct_rank(out, "pb", by)
    out["ep_pct"] = _pct_rank(out, "ep", by)
    out["amt_pct"] = _pct_rank(out, "amt20", by)
    out["ret20_pct"] = _pct_rank(out, "ret20", by)
    out["elastic_np_pct"] = _pct_rank(out, "np_yoy", by)

    out["risk_tags"] = out.apply(_risk_tags, axis=1)
    out["role_tags"] = out.apply(
        lambda r: ",".join(k for k, c in (("leader", "is_leader"), ("core", "is_core"),
                                          ("elastic", "is_elastic"), ("follow", "is_follow"))
                           if bool(r.get(c)))
        or ("excluded" if bool(r.get("is_excluded")) else ""),
        axis=1,
    )
    out["trade_date"] = day
    keep = [
        "trade_date", "board_id", "ts_code", "name",
        "is_leader", "is_core", "is_elastic", "is_follow", "is_excluded",
        "role_tags", "risk_tags",
        "ret20", "ret20_pct", "dd20", "circ_mv", "amt20", "amt_pct",
        "pb", "ep", "pb_pct", "ep_pct", "pe_ttm", "dv_ratio", "turnover_rate",
        "np_yoy", "elastic_np_pct", "roe_yearly",
        "price", "v_close_fwd",
    ]
    return out[[c for c in keep if c in out.columns]].copy()


def _truthy(v: Any) -> bool:
    """左连接来的缺失值是 NaN，而 ``bool(nan)`` 是 True——必须显式挡掉。"""
    if v is None:
        return False
    try:
        if isinstance(v, float) and np.isnan(v):
            return False
    except (TypeError, ValueError):
        pass
    return bool(v)


def _risk_tags(row: pd.Series) -> str:
    tags: list[str] = []
    if _truthy(row.get("is_st")):
        tags.append("ST")
    if _truthy(row.get("neg_forecast")):
        tags.append("预亏/首亏/续亏")
    try:
        if float(row.get("profit_dedt")) < 0:
            tags.append("扣非为负")
    except (TypeError, ValueError):
        pass
    try:
        if float(row.get("debt_to_assets")) >= 85.0:
            tags.append("负债率≥85%")
    except (TypeError, ValueError):
        pass
    try:
        if float(row.get("n_cashflow_act")) < 0:
            tags.append("经营现金流为负")
    except (TypeError, ValueError):
        pass
    return "、".join(tags)


def _forward_close(day: str, codes: list[str]) -> pd.DataFrame:
    """动态前复权展示价：``close × (当日 adj_factor / 最新 adj_factor)``。

    前复权的定义是「让最新价等于真实价、把历史价按复权因子缩下去」，
    因此是除以最新因子；写成乘最新因子会把价格放大（首版就写错了，偏差可达 4%）。
    """
    px = read_dataset("stock_daily", "normalized", start=day, end=day, date_col="trade_date")
    adj = read_dataset("stock_adj_factor", "normalized", date_col="trade_date")
    if px.empty or adj.empty:
        return pd.DataFrame(columns=["ts_code", "close", "close_fwd"])
    px = px[px["ts_code"].isin(codes)][["ts_code", "close"]].copy()
    px["close"] = _num(px["close"])
    adj["adj_factor"] = _num(adj["adj_factor"])
    latest = (adj.dropna(subset=["adj_factor"]).sort_values("trade_date")
              .groupby("ts_code", observed=True).tail(1)[["ts_code", "adj_factor"]]
              .rename(columns={"adj_factor": "adj_latest"}))
    today = adj[adj["trade_date"] == day][["ts_code", "adj_factor"]].rename(columns={"adj_factor": "adj_day"})
    out = px.merge(latest, on="ts_code", how="left").merge(today, on="ts_code", how="left")
    ratio = out["adj_day"] / out["adj_latest"]
    out["close_fwd"] = np.where(np.isfinite(ratio) & (ratio > 0), out["close"] * ratio, out["close"])
    return out[["ts_code", "close", "close_fwd"]]


# ---------------------------------------------------------------- 汇总与落盘
def build_snapshots(*, persist: bool = True) -> dict[str, Any]:
    from .rules import pool_status

    day = anchor_date()
    board = build_board_rank(day)
    if board.empty:
        return {"status": "empty", "anchor_date": day}
    board = pool_status(board, day)
    etf = build_etf_rank(board, day)
    stock = build_stock_rank(day)

    meta = {
        "status": "ok",
        "anchor_date": day,
        "built_at": now_utc_iso(),
        "board_rows": int(len(board)),
        "etf_rows": int(len(etf)),
        "stock_rows": int(len(stock)),
        "executable_boards": int(board["executable"].sum()) if not board.empty else 0,
        "cash_slot_share": float(board["cash_slot_share"].mean()) if not board.empty else None,
    }

    if persist:
        def _write(df: pd.DataFrame, dataset: str, pk: tuple[str, ...]) -> None:
            """整分区替换，而不是 upsert。

            这三张表是**派生快照**：每次刷新都应当完整重写。用 upsert 时，
            被删掉的列会以 NaN 形式残留在旧行里（本阶段就踩过：`tracking_error`
            改名后旧列仍留在 parquet 中），schema 会持续漂移。
            """
            if df.empty:
                return
            df = df.copy()
            df["fetched_at"] = now_utc_iso()
            df["year"] = pd.to_datetime(df["trade_date"]).dt.year
            # 单日快照表：整表覆盖 + 清掉其它年份的陈旧分区。
            # 旧写法按 chunk 循环且不清理旧年，跨年后 2026 与 2027 两期并存，
            # 未限 trade_date 的查询会把榜单返回成双倍行数。
            replace_year_partition(
                df, "research", dataset, pk=pk, source="p8.snapshot", drop_stale_years=True
            )

        _write(board, BOARD_DATASET, ("trade_date", "board_id"))
        _write(etf, ETF_DATASET, ("trade_date", "board_id", "etf_code"))
        _write(stock, STOCK_DATASET, ("trade_date", "board_id", "ts_code"))

        meta_df = pd.DataFrame([{
            "trade_date": day,
            "built_at": meta["built_at"],
            "board_rows": meta["board_rows"],
            "etf_rows": meta["etf_rows"],
            "stock_rows": meta["stock_rows"],
            "executable_boards": meta["executable_boards"],
            "cash_slot_share": meta["cash_slot_share"],
            "fetched_at": meta["built_at"],
            "year": int(day[:4]),
        }])
        upsert_year_partition(meta_df, "research", META_DATASET, pk=("trade_date",), source="p8.snapshot")

    logger.info("p8 snapshots built: %s", meta)
    return meta
