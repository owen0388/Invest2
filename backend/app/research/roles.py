"""P7 板块内个股角色画像（as-of 回看窗，严格无前视）。

角色是**结构化标签**，不是分数、不是推荐：``leader / core / elastic / follow / excluded``。
一只股票可同时带多个标签（独立多标签，非互斥优先级）。

规则全部在**调仓日当天可见的数据**上计算（加固#1）
----------------------------------------------------
* 回看窗 ``LOOKBACK_DAYS = 20`` 个交易日；
* ``leader``：窗内涨幅在板块内排前 30% **且** 窗内回撤小于板块中位数；
* ``core``：流通市值排前 40% **且** 20 日日均成交额排前 40% **且** 年化 ROE ≥ 板块中位数；
* ``elastic``：扣非净利同比 ≥ 板块 70 分位；
* ``follow``：既非 leader 也非 core 也非 elastic（但仍未被排除）；
* ``excluded``：触雷，一票否决（见下）。

**禁止用任何未来收益定义角色**。回撤用的是「窗内最高点到当日」的回落幅度，
只回看过去，不含当日之后的信息。

排雷字段范围（加固#5a，零新接口）
----------------------------------
仅用 P1 已落盘且通过 PIT 审计的字段：

* ST 区间（``st_intervals``，P1 重建）
* 业绩预告预亏/首亏/续亏（``fin_forecast``，PIT 按 ann_date）
* 扣非净利润为负（``fin_indicator.profit_dedt``）
* 资产负债率过高（``fin_indicator.debt_to_assets`` ≥ 85%）
* 经营现金流为负（``fin_cashflow.n_cashflow_act``）

``fina_audit``（审计意见）与 ``pledge_stat``（质押率）**不在 P1 库内**，
记为 P7 范围外，本模块不调用任何新接口。
"""

from __future__ import annotations

from typing import Any, Iterable

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..db.lake import read_dataset
from .fundamental import _load_cashflow, _load_indicator, resolve_pit

logger = get_logger(__name__)

# ---- 预注册参数（跑任何回测之前写死，禁止事后调整）----
LOOKBACK_DAYS = 20
LEADER_RET_PCT = 0.70      # 涨幅分位 ≥ 70% 即进入前 30%
CORE_SIZE_PCT = 0.60       # 市值/成交额分位 ≥ 60% 即前 40%
ELASTIC_NP_PCT = 0.70      # 扣非增速分位 ≥ 70%
# 资产负债率单位是**百分数**（Tushare 原值 40.08 表示 40.08%），阈值 85 即 85%，
# 早期误写成 0.85 会把几乎所有股票判为触雷
DEBT_CEILING = 85.0
NEG_FORECAST_DAYS = 180    # 预亏/首亏/续亏的回看天数
ROLE_ORDER = ("leader", "core", "elastic")

NEG_TYPES = ("预亏", "首亏", "续亏", "增亏")

# 行情特征与财务特征必须分开命名空间：早期版本把 ret20/dd20 也塞进财务列，
# 合并后变成 ret20_x / ret20_y，角色判定直接拿不到列
PRICE_COLUMNS = ("ret20", "dd20", "amt20", "circ_mv")
FIN_COLUMNS = ("roe_yearly", "np_yoy", "profit_dedt", "debt_to_assets", "n_cashflow_act")
FACTOR_COLUMNS = (*PRICE_COLUMNS, *FIN_COLUMNS)


# ------------------------------------------------------------------ 行情特征
def _price_features(day: str, codes: Iterable[str], calendar: list[str]) -> pd.DataFrame:
    """单日 as-of：回溯 LOOKBACK_DAYS 个交易日，算涨幅与窗内回撤。

    取价口径与执行引擎一致：``stock_daily.close × stock_adj_factor``（后复权）。
    P7 首版用的是未复权收盘价，除权日会被当成下跌，20 日涨幅与回撤都会失真
    （实测 leader 标签因此翻转约 1.2%）。这里只换取价，**回看窗长度与分位阈值
    一概不动**——参数零改动。

    复权因子额外往前多读 10 个交易日，避免窗口首日缺因子时只能退回未复权。
    """
    codes = list(codes)
    if not codes or day not in calendar:
        return pd.DataFrame(columns=["ts_code", "ret20", "dd20", "amt20"])
    i = calendar.index(day)
    start = calendar[max(0, i - LOOKBACK_DAYS)]
    adj_start = calendar[max(0, i - LOOKBACK_DAYS - 10)]

    px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
    if px.empty:
        return pd.DataFrame(columns=["ts_code", "ret20", "dd20", "amt20"])
    px = px[px["ts_code"].isin(codes)].copy()
    for c in ("close", "amount"):
        px[c] = pd.to_numeric(px[c], errors="coerce")

    adj = read_dataset("stock_adj_factor", "normalized", start=adj_start, end=day, date_col="trade_date")
    if adj.empty:
        px["adj_factor"] = 1.0
    else:
        adj = adj[adj["ts_code"].isin(codes)].copy()
        adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")
        px = px.merge(adj[["ts_code", "trade_date", "adj_factor"]],
                      on=["ts_code", "trade_date"], how="left")

    px = px.sort_values(["ts_code", "trade_date"], kind="mergesort")
    # 因子在两个除权日之间是常数，前向填充是正确做法；从未有过因子的票按 1.0 处理
    px["adj_factor"] = px.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
    px["close_adj"] = px["close"] * px["adj_factor"]

    window = px[px["trade_date"] >= start]
    g = window.groupby("ts_code", observed=True)
    first = g["close_adj"].transform("first")
    peak = g["close_adj"].transform("max")
    out = pd.DataFrame({
        "ts_code": window["ts_code"],
        "trade_date": window["trade_date"],
        "ret20": window["close_adj"] / first - 1.0,
        "dd20": 1.0 - window["close_adj"] / peak,   # 距窗内最高点的回落，只回看过去
        "amt20": g["amount"].transform("mean"),
    })
    out = out[out["trade_date"] == day].drop(columns=["trade_date"])
    return out.drop_duplicates("ts_code")


def _basic_features(day: str, codes: Iterable[str]) -> pd.DataFrame:
    df = read_dataset("stock_daily_basic", "normalized", start=day, end=day, date_col="trade_date")
    if df.empty:
        return pd.DataFrame(columns=["ts_code", "circ_mv"])
    df = df[df["ts_code"].isin(list(codes))].copy()
    df["circ_mv"] = pd.to_numeric(df["circ_mv"], errors="coerce")
    return df[["ts_code", "circ_mv"]].drop_duplicates("ts_code")


# ------------------------------------------------------------------ 财务 PIT
def financial_snapshot(days: list[str], codes: list[str]) -> pd.DataFrame:
    """(ts_code, trade_date) 的 PIT 财务快照（只在给定交易日落一行）。"""
    if not days or not codes:
        return pd.DataFrame(columns=["ts_code", "trade_date", *FIN_COLUMNS])
    grid = pd.MultiIndex.from_product([codes, days], names=["ts_code", "trade_date"]).to_frame(index=False)

    ind = _load_indicator()
    cf = _load_cashflow()
    state = grid.copy()
    if not ind.empty:
        cols = [c for c in ("roe_yearly", "np_yoy", "profit_dedt", "debt_to_assets") if c in ind.columns]
        st = resolve_pit(ind, grid, value_cols=cols)
        state = state.merge(st, on=["ts_code", "trade_date"], how="left")
    if not cf.empty:
        st = resolve_pit(cf, grid, value_cols=["n_cashflow_act"])
        state = state.merge(st, on=["ts_code", "trade_date"], how="left")
    for c in FIN_COLUMNS:
        if c not in state.columns:
            state[c] = np.nan
    keep = ["ts_code", "trade_date", *FIN_COLUMNS]
    return state[[c for c in keep if c in state.columns]]


def st_flags(days: list[str], codes: list[str]) -> pd.DataFrame:
    """(ts_code, trade_date) 是否处于 ST 区间。

    统一复用 ``reference.build_st_interval_rows``：先在完整更名序列上用后续摘帽行
    截断空 ``end_date``，再筛选 ``is_st=True`` 区间，避免历史 ST 行因缺 ``end_date``
    被错判成永久 ST。
    """
    from ..sync.reference import build_st_interval_rows

    nc = read_dataset("stock_namechange", "normalized", date_col="start_date")
    if nc.empty or "name" not in nc.columns:
        return pd.DataFrame(columns=["ts_code", "trade_date", "is_st"])

    code_set = set(codes)
    nc = nc[nc["ts_code"].astype(str).isin(code_set)]
    if nc.empty:
        return pd.DataFrame(columns=["ts_code", "trade_date", "is_st"])

    intervals_all = build_st_interval_rows(nc)
    spans: dict[str, list[tuple[str, str, bool]]] = {}
    for row in intervals_all:
        if not row["is_st"]:
            continue
        en = str(row["end_date"])
        is_open = en in ("", "None", "nan", "unknown")
        spans.setdefault(str(row["ts_code"]), []).append(
            (str(row["start_date"]), "9999-12-31" if is_open else en, is_open)
        )
    if not spans:
        return pd.DataFrame(columns=["ts_code", "trade_date", "is_st"])

    out = []
    for code, intervals in spans.items():
        for day in days:
            if any((s <= day <= e) if is_open else (s <= day < e) for s, e, is_open in intervals):
                out.append({"ts_code": code, "trade_date": day, "is_st": True})
    df = pd.DataFrame(out)
    if df.empty:
        return pd.DataFrame(columns=["ts_code", "trade_date", "is_st"])
    return df


def negative_forecast_flags(days: list[str], codes: list[str]) -> pd.DataFrame:
    """近 NEG_FORECAST_DAYS 天发布过「预亏/首亏/续亏/增亏」的票（PIT 按 ann_date）。"""
    fc = read_dataset("fin_forecast", "normalized", date_col="end_date")
    if fc.empty or "type" not in fc.columns:
        return pd.DataFrame(columns=["ts_code", "trade_date", "neg_forecast"])
    fc = fc[["ts_code", "ann_date", "type"]].dropna(subset=["ann_date"])
    fc = fc[fc["ts_code"].isin(set(codes))]
    fc = fc[fc["type"].astype(str).isin(NEG_TYPES)]
    if fc.empty:
        return pd.DataFrame(columns=["ts_code", "trade_date", "neg_forecast"])

    fc["ann_date"] = pd.to_datetime(fc["ann_date"], format="%Y-%m-%d")
    rows = []
    for day in days:
        t = pd.Timestamp(day)
        lo = t - pd.Timedelta(days=NEG_FORECAST_DAYS)
        hit = fc[(fc["ann_date"] >= lo) & (fc["ann_date"] <= t)]["ts_code"].unique()
        for code in hit:
            rows.append({"ts_code": code, "trade_date": day, "neg_forecast": True})
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=["ts_code", "trade_date", "neg_forecast"])


# ------------------------------------------------------------------ 角色切分
def label_roles(frame: pd.DataFrame) -> pd.DataFrame:
    """在一个板块-日的成分截面上打标签（纯函数，便于单测）。

    输入需含 ret20 / dd20 / circ_mv / amt20 / roe_yearly / np_yoy / 排雷标记。
    """
    df = frame.copy()
    n = len(df)
    if n == 0:
        return df.assign(**{f"is_{r}": pd.Series(dtype=bool) for r in (*ROLE_ORDER, "follow", "excluded")})

    def pct_rank(s: pd.Series) -> pd.Series:
        return pd.to_numeric(s, errors="coerce").rank(pct=True)

    ret_p = pct_rank(df["ret20"])
    mv_p = pct_rank(df["circ_mv"])
    amt_p = pct_rank(df["amt20"])
    np_p = pct_rank(df["np_yoy"])
    roe = pd.to_numeric(df["roe_yearly"], errors="coerce")
    dd = pd.to_numeric(df["dd20"], errors="coerce")

    # 排雷：一票否决
    excl = (
        df.get("is_st", pd.Series(False, index=df.index)).fillna(False).astype(bool)
        | df.get("neg_forecast", pd.Series(False, index=df.index)).fillna(False).astype(bool)
        | (pd.to_numeric(df.get("profit_dedt"), errors="coerce") < 0)
        | (pd.to_numeric(df.get("debt_to_assets"), errors="coerce") >= DEBT_CEILING)
        | (pd.to_numeric(df.get("n_cashflow_act"), errors="coerce") < 0)
    )
    df["is_excluded"] = excl

    dd_med = dd.median()
    roe_med = roe.median()

    df["is_leader"] = (ret_p >= LEADER_RET_PCT) & (dd < dd_med) & ~df["is_excluded"]
    df["is_core"] = (
        (mv_p >= CORE_SIZE_PCT) & (amt_p >= CORE_SIZE_PCT) & (roe >= roe_med) & ~df["is_excluded"]
    )
    df["is_elastic"] = (np_p >= ELASTIC_NP_PCT) & ~df["is_excluded"]
    df["is_follow"] = ~(df["is_leader"] | df["is_core"] | df["is_elastic"]) & ~df["is_excluded"]
    return df


def build_role_snapshot(
    selections: pd.DataFrame,
    *,
    calendar: list[str],
) -> pd.DataFrame:
    """对 W-buffer 每个调仓日 × 每个入选板块，输出成分股角色标签。

    ``selections``: 含 ``rebalance_date`` 与 ``selected``（逗号分隔 board_id）。
    """
    from .breadth import CALIBERS, _membership_long

    dates = sorted(selections["rebalance_date"].astype(str).unique())
    if not dates:
        return pd.DataFrame()

    # 兼容两种输入：P6 明细（selected 逗号串）与 p7_engine.load_selections（board_list）
    if "board_list" not in selections.columns:
        selections = selections.copy()
        selections["board_list"] = selections["selected"].astype(str).str.split(",")

    # 先用 csi_exact 口径（A 轨），再补 sw（B 轨所需）
    frames: list[pd.DataFrame] = []
    all_codes: set[str] = set()
    member_index: dict[tuple[str, str], list[str]] = {}

    for label, cfg in CALIBERS.items():
        for day in dates:
            long = _membership_long([day], cfg["member_caliber"])
            if long.empty:
                continue
            boards_today = set(
                selections.loc[selections["rebalance_date"] == day, "board_list"].explode().dropna()
            )
            long = long[long["board_id"].isin(boards_today)]
            if long.empty:
                continue
            for board_id, sub in long.groupby("board_id", observed=True):
                member_index[(day, board_id)] = sorted(sub["ts_code"].unique().tolist())
                all_codes |= set(sub["ts_code"].unique())

    if not member_index:
        return pd.DataFrame()

    codes = sorted(all_codes)
    fin = financial_snapshot(dates, codes)
    st = st_flags(dates, codes)
    neg = negative_forecast_flags(dates, codes)

    fin = fin.merge(st, on=["ts_code", "trade_date"], how="left")
    fin = fin.merge(neg, on=["ts_code", "trade_date"], how="left")

    # 按「日」批量取价：同一天的所有板块共用一次 parquet 读取
    by_day: dict[str, dict[str, list[str]]] = {}
    for (day, board_id), members in member_index.items():
        by_day.setdefault(day, {})[board_id] = members

    for day in sorted(by_day):
        boards = by_day[day]
        codes_today = sorted({c for ms in boards.values() for c in ms})
        px = _price_features(day, codes_today, calendar)
        basic = _basic_features(day, codes_today)
        snap = fin[fin["trade_date"] == day].drop(columns=["trade_date"])
        for board_id, members in boards.items():
            frame = pd.DataFrame({"ts_code": members})
            frame = frame.merge(px, on="ts_code", how="left").merge(basic, on="ts_code", how="left")
            frame = frame.merge(snap[snap["ts_code"].isin(members)], on="ts_code", how="left")
            frame["trade_date"] = day
            frame["board_id"] = board_id
            frames.append(label_roles(frame))

    out = pd.concat(frames, ignore_index=True)
    return out
