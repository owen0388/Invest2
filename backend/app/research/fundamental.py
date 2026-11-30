"""P6 板块级基本面景气维度（Layer 3：``data/research/board_fundamental``）。

PIT 铁律（本模块的全部复杂度都来自这一条）
------------------------------------------
一律以 **公告日** 为准：财报用 ``f_ann_date``（缺失回退 ``ann_date``），
预告/快报用 ``ann_date``。**严禁用 ``end_date`` 代替公告日**——那是典型的未来函数：
2020-01-02 时点根本看不到 2019 年报（4 月才披露）。

同一 ``end_date`` 常有更正公告（多次不同 ``f_ann_date``）。规则（P6 指令修订#B）：

1. 取「截至 t 已公告的最新一期报告」：在 ``ann <= t`` 的行里，先取 **max(end_date)**；
2. 同一 ``end_date`` 取 ``ann <= t`` 中 **最新的一条**（更正后的版本）。

这两步不能合并成一个 as-of：年报可能晚于次季报披露（4/30 双截止），
若只按 ann 取最新一行，会把「刚发的年报」误当成「比一季报更新」。
实现上用两次 ``merge_asof``：先 cummax 求当期 end_date，再按 (ts_code, end_date)
取该期的最后版本。

指标口径
--------
=============  =========================================================  ==================
字段            定义                                                        数据源
=============  =========================================================  ==================
rev_yoy        营收同比 = revenue / revenue(去年同期) - 1                    fin_income（自算）
np_dedt_yoy    扣非净利同比（缺失回退净利同比）                              fin_indicator
rev_accel      营收同比 − 上一期财报的营收同比（边际改善）                     fin_indicator/income
roe_ttm        年化 ROE（``roe_yearly``，跨季度可比）                        fin_indicator
ocf_np_ratio   经营现金流 / 净利润（仅净利润 > 0 的成员）                     fin_cashflow
forecast_pos   近 90 自然日发布预告/快报的成员中「正面」占比，无样本置 NaN      fin_forecast/express
=============  =========================================================  ==================

为什么 ``roe`` 用 ``roe_yearly`` 而不是 ``roe``：``roe`` 是期间累计值，
一季报 3% 与年报 12% 不可比；直接取中位数会做出「每年 4 月 ROE 跳水」的假信号。

极端值防护
----------
* ``ocf_np_ratio`` 只统计净利润 > 0 的成员（否则负负得正，垃圾股反而显得「现金流好」）；
* 单只股票的比值先截断到 [-10, 10]，再做板块中位数。
* 覆盖率低于 30% 时该板块当日置空，不用 3 只票代表整个板块。
"""

from __future__ import annotations

from typing import Any, Iterable

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import prune_after, read_dataset, upsert_year_partition
from .boards import load_boards
from .breadth import CALIBERS, _membership_long
from .common import clamp_end
from .signals import QUANTILE_MIN_PERIODS, QUANTILE_WINDOW

logger = get_logger(__name__)

DATASET = "board_fundamental"
START = "2019-06-03"          # 与 Layer 3 其余表同起点，给 250 日分位留预热
COVERAGE_FLOOR = 0.30
RATIO_CLIP = 10.0
FORECAST_WINDOW_DAYS = 90
# 财报陈旧度上限：超过 400 天没有新报告（退市/长期停牌）就视为不可用，
# 否则 backward as-of 会把最后一份财报永久延续到今天的板块中位数里。
MAX_FIN_AGE_DAYS = 400

# 预告类型 -> 是否「正面」
POSITIVE_TYPES = ("预增", "略增", "扭亏", "续盈")

QUANTILE_MAP: dict[str, str] = {
    "rev_yoy_med": "q_rev_yoy",
    "np_dedt_yoy_med": "q_np_yoy",
    "rev_accel_med": "q_rev_accel",
    "roe_ttm_med": "q_roe",
    "ocf_np_ratio_med": "q_ocf",
    "forecast_pos_ratio": "q_fcst",
}

FACTOR_LABELS = {
    "q_rev_yoy": "营收同比分位",
    "q_np_yoy": "扣非净利同比分位",
    "q_rev_accel": "营收同比加速度分位",
    "q_roe": "年化 ROE 分位",
    "q_ocf": "经营现金流/净利分位",
    "q_fcst": "预告正面占比分位",
}


# ------------------------------------------------------------------ 源数据
def _num(df: pd.DataFrame, cols: Iterable[str]) -> pd.DataFrame:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _prev_quarter_end(end_dates: pd.Series) -> pd.Series:
    """按日历推算上一季度末（YYYY-MM-DD），避免多版本表 shift(1) 误把更正行当上一期。"""
    dt = pd.to_datetime(end_dates, format="%Y-%m-%d", errors="coerce")
    return (dt - pd.offsets.QuarterEnd(1)).dt.strftime("%Y-%m-%d")


def _load_income() -> pd.DataFrame:
    """fin_income：revenue + 去年同期 revenue，算出营收同比。"""
    df = read_dataset("fin_income", "normalized", date_col="end_date")
    if df.empty:
        return df
    df = df.copy()
    df["ann"] = df["f_ann_date"].where(df["f_ann_date"].notna(), df["ann_date"])
    df = df[["ts_code", "end_date", "ann", "revenue", "n_income_attr_p"]].dropna(subset=["ann", "end_date"])
    df = _num(df, ["revenue", "n_income_attr_p"])
    # 同一 (ts_code, end_date, ann) 可能有多条（不同报表类型），保留 revenue 非空且最后一条
    df = df.dropna(subset=["revenue"]).sort_values(["ts_code", "end_date", "ann"])
    df = df.drop_duplicates(["ts_code", "end_date", "ann"], keep="last")

    # 去年同期营收：在同一张版本表里，按 ann 做 as-of（只用当时已公告的版本）
    df["end_prev"] = (
        pd.to_datetime(df["end_date"], format="%Y-%m-%d") - pd.DateOffset(years=1)
    ).dt.strftime("%Y-%m-%d")
    df = df.reset_index(drop=True)
    df["_row"] = np.arange(len(df))
    left = df[["_row", "ts_code", "end_prev", "ann"]].rename(columns={"end_prev": "end_date"})
    left["_t"] = pd.to_datetime(left["ann"])
    # pandas 2.2 的 merge_asof 要求 on 键全局有序（by 键的分组由内部处理）
    left = left.sort_values("_t", kind="mergesort")
    right = df[["ts_code", "end_date", "ann", "revenue"]].copy()
    right["_t"] = pd.to_datetime(right["ann"])
    right = right.rename(columns={"revenue": "revenue_prev"}).sort_values("_t", kind="mergesort")
    merged = pd.merge_asof(
        left, right, on="_t", by=["ts_code", "end_date"], direction="backward"
    )
    # merge_asof 保留了 left 的行序，而 left 已被按 _t 排序——必须用 _row 还原到原行，
    # 不能直接 to_numpy() 按位置回填（否则整列错位，且错得「看起来全是 NaN」）
    df["revenue_prev"] = merged.set_index("_row")["revenue_prev"].reindex(df["_row"]).to_numpy()
    df["rev_yoy_calc"] = np.where(
        df["revenue_prev"].gt(0), df["revenue"] / df["revenue_prev"] - 1.0, np.nan
    ) * 100.0

    # 加速度 = 本期营收同比 − 上一期营收同比（同样按 ann 做 as-of，只用当时可见的版本）。
    # 放在版本表里算，而不是在「每日快照」上做前向填充——后者会在每年 1 月断档，
    # 凭空造出每年头三个月的覆盖率空洞。
    # 加速度 = 本期同比 − **上一季度**同比（环比加速度）。
    # 旧实现取 end_prev（去年同期）=> 算成了「同比的同比」，与 fin_indicator 的 accel_ind
    # （环比上一季）不是同一个数学量，两者还共用同一列名做兜底，语义会打架。
    # 这里统一为环比，按日历确定上一季度末并在「当时已公告的版本」里做 as-of，
    # 避免多版本表直接 shift(1) 把同一报告期的更正公告误当成上一季（或缺期时跨多季相减）。
    prev_q = _prev_quarter_end(df["end_date"])
    left2 = pd.DataFrame({
        "_row": df["_row"].to_numpy(),
        "ts_code": df["ts_code"].to_numpy(),
        "end_date": prev_q.to_numpy(),
        "ann": df["ann"].to_numpy(),
    }).dropna(subset=["end_date"])
    left2["_t"] = pd.to_datetime(left2["ann"])
    left2 = left2.sort_values("_t", kind="mergesort")
    right2 = df[["ts_code", "end_date", "ann", "rev_yoy_calc"]].copy()
    right2["_t"] = pd.to_datetime(right2["ann"])
    # 显式改名，不依赖 merge_asof 的 suffixes——suffixes 只在左右同名列时才生效，
    # left2 没有 rev_yoy_calc 列，结果列名会保持原名，取 "_p" 后缀会 KeyError。
    right2 = right2.rename(columns={"rev_yoy_calc": "rev_yoy_prev_src"}).sort_values("_t", kind="mergesort")
    merged2 = pd.merge_asof(
        left2, right2, on="_t", by=["ts_code", "end_date"], direction="backward"
    )
    df["rev_yoy_prev"] = merged2.set_index("_row")["rev_yoy_prev_src"].reindex(df["_row"]).to_numpy()
    df["rev_accel"] = df["rev_yoy_calc"] - df["rev_yoy_prev"]
    return df


def _load_indicator() -> pd.DataFrame:
    """fin_indicator 无 f_ann_date 字段，只能用 ann_date（表内即为公告日）。"""
    df = read_dataset("fin_indicator", "normalized", date_col="end_date")
    if df.empty:
        return df
    df = df.copy()
    df["ann"] = df["ann_date"]
    cols = ["ts_code", "end_date", "ann", "or_yoy", "netprofit_yoy", "dt_netprofit_yoy",
            "roe_yearly", "profit_dedt", "debt_to_assets"]
    df = df[[c for c in cols if c in df.columns]].dropna(subset=["ann", "end_date"])
    df = _num(df, ["or_yoy", "netprofit_yoy", "dt_netprofit_yoy", "roe_yearly",
                   "profit_dedt", "debt_to_assets"])
    df = df.sort_values(["ts_code", "end_date", "ann"]).drop_duplicates(
        ["ts_code", "end_date", "ann"], keep="last"
    )
    # 净利同比优先扣非，缺失回退净利润同比
    df["np_yoy"] = df["dt_netprofit_yoy"].where(df["dt_netprofit_yoy"].notna(), df["netprofit_yoy"])

    # 营收同比加速度的兜底来源：fin_indicator.or_yoy 有更长的连续历史，
    # 用它做「本报告期 − 上一报告期」，可比只能靠 fin_income 自算提前覆盖半年以上。
    # 关键：必须先在 (ts_code, end_date) 上取**最终版本**，否则同一报告期的更正公告
    # 会被当成「上一期」，算出 0。
    # 上一季度 or_yoy：**必须**按 (ts_code, 日历上一季 end_date) 做 as-of，
    # 只用该行公告日之前已披露的版本：既避免取全历史最终版本造成未来函数，
    # 也避免在多版本表上直接 shift(1) 把同一报告期的更正公告误当成上一期。
    df = df.sort_values(["ts_code", "end_date", "ann"], kind="mergesort").reset_index(drop=True)
    prev_q = _prev_quarter_end(df["end_date"])
    left = pd.DataFrame({
        "_row": np.arange(len(df)),
        "ts_code": df["ts_code"].to_numpy(),
        "end_date": prev_q.to_numpy(),
        "ann": df["ann"].to_numpy(),
    }).dropna(subset=["end_date"])
    left["_t"] = pd.to_datetime(left["ann"])
    left = left.sort_values("_t", kind="mergesort")
    right = df[["ts_code", "end_date", "ann", "or_yoy"]].copy()
    right["_t"] = pd.to_datetime(right["ann"])
    right = right.rename(columns={"or_yoy": "or_yoy_prev_period"}).sort_values("_t", kind="mergesort")
    merged = pd.merge_asof(
        left, right, on="_t", by=["ts_code", "end_date"], direction="backward"
    )
    df["or_yoy_prev_period"] = (
        merged.set_index("_row")["or_yoy_prev_period"].reindex(pd.Index(range(len(df)))).to_numpy()
    )
    df["accel_ind"] = df["or_yoy"] - df["or_yoy_prev_period"]
    return df


def _load_cashflow() -> pd.DataFrame:
    df = read_dataset("fin_cashflow", "normalized", date_col="end_date")
    if df.empty:
        return df
    df = df.copy()
    df["ann"] = df["f_ann_date"].where(df["f_ann_date"].notna(), df["ann_date"])
    # 只用 n_cashflow_act：fin_cashflow.net_profit 仅 51.8% 有值，
    # 净利润一律从 fin_income.n_income_attr_p（归母净利，覆盖率 100%）取
    cols = ["ts_code", "end_date", "ann", "n_cashflow_act"]
    df = df[[c for c in cols if c in df.columns]].dropna(subset=["ann", "end_date"])
    df = _num(df, ["n_cashflow_act"])
    df = df.sort_values(["ts_code", "end_date", "ann"]).drop_duplicates(
        ["ts_code", "end_date", "ann"], keep="last"
    )
    return df


# ------------------------------------------------------------------ PIT 解析
def resolve_pit(
    versions: pd.DataFrame,
    grid: pd.DataFrame,
    *,
    value_cols: list[str],
    ann_col: str = "ann",
    date_col: str = "trade_date",
    max_age_days: int | None = None,
) -> pd.DataFrame:
    """把「公告版本表」解析成「每只票每个交易日的当期财务快照」。

    ``versions``: (ts_code, end_date, ann, *value_cols)，同一 (ts, end, ann) 唯一。
    ``grid``: (ts_code, trade_date)。

    两步（不可合并，见模块 docstring）：
    1. ``cummax(end_date)`` 求截至 t 已公告的最新报告期；
    2. 按 (ts_code, 该期) 取 ``ann <= t`` 的最后一个版本。

    ``max_age_days`` 给「财报陈旧度」设上限：退市股的最后一份财报会被 backward as-of
    无限期延续，不清掉会让板块中位数里长期混进僵尸财报。``None`` 表示不限制（兼容旧行为）。
    """
    if versions.empty or grid.empty:
        return grid.assign(**{c: np.nan for c in value_cols})

    ver = versions.sort_values(["ts_code", ann_col, "end_date"], kind="mergesort").copy()
    # cummax 不支持 object 列，先在 datetime 上滚动出「截至该公告日的最新报告期」，再转回字符串
    ver["_end_dt"] = pd.to_datetime(ver["end_date"])
    ver["_target_end"] = (
        ver.groupby("ts_code", observed=True)["_end_dt"].cummax().dt.strftime("%Y-%m-%d")
    )
    ver["_t"] = pd.to_datetime(ver[ann_col])

    g = grid.copy()
    g["_t"] = pd.to_datetime(g[date_col])
    g = g.sort_values("_t", kind="mergesort")

    step1 = pd.merge_asof(
        g,
        ver[["ts_code", "_t", "_target_end"]].sort_values("_t", kind="mergesort"),
        on="_t", by="ts_code", direction="backward",
    )

    # 第二步：同一 end_date 的最后一个版本
    ver2 = versions.sort_values(["ts_code", "end_date", ann_col], kind="mergesort").copy()
    ver2["_t"] = pd.to_datetime(ver2[ann_col])
    ver2["_ann"] = ver2["_t"]          # 保留「这一版是哪天公告的」，用于陈旧度判定
    ver2 = ver2.sort_values("_t", kind="mergesort")
    q = step1[["ts_code", date_col, "_t", "_target_end"]].rename(columns={"_target_end": "end_date"})
    q = q.dropna(subset=["end_date"]).sort_values("_t", kind="mergesort")
    step2 = pd.merge_asof(
        q, ver2.drop(columns=[ann_col]), on="_t", by=["ts_code", "end_date"],
        direction="backward", suffixes=("", "_ver"),
    )
    out = step1[["ts_code", date_col]].merge(
        step2[["ts_code", date_col, "end_date", "_ann"] + value_cols],
        on=["ts_code", date_col], how="left",
    )
    if max_age_days is not None and "_ann" in out.columns:
        age = (pd.to_datetime(out[date_col]) - out["_ann"]).dt.days
        stale = age > max_age_days
        for c in value_cols:
            out.loc[stale, c] = np.nan
        out.loc[stale, "end_date"] = None
    out = out.drop(columns=["_ann"], errors="ignore")
    return out


# ------------------------------------------------------------------ 预告事件
def forecast_events() -> pd.DataFrame:
    """(ts_code, ann_date, is_positive) —— 预告与快报合并成统一事件流。"""
    frames: list[pd.DataFrame] = []

    fc = read_dataset("fin_forecast", "normalized", date_col="end_date")
    if not fc.empty and "type" in fc.columns:
        sub = fc[["ts_code", "ann_date", "type"]].dropna(subset=["ann_date"]).copy()
        sub["is_positive"] = sub["type"].astype(str).isin(POSITIVE_TYPES)
        frames.append(sub[["ts_code", "ann_date", "is_positive"]])

    ex = read_dataset("fin_express", "normalized", date_col="end_date")
    if not ex.empty and "yoy_net_profit" in ex.columns:
        sub = ex[["ts_code", "ann_date", "yoy_net_profit"]].dropna(subset=["ann_date"]).copy()
        sub["yoy_net_profit"] = pd.to_numeric(sub["yoy_net_profit"], errors="coerce")
        sub["is_positive"] = sub["yoy_net_profit"] > 0
        frames.append(sub[["ts_code", "ann_date", "is_positive"]])

    if not frames:
        return pd.DataFrame(columns=["ts_code", "ann_date", "is_positive"])
    out = pd.concat(frames, ignore_index=True)
    # 同一天同一票可能既有预告又有快报：任一为正面即算正面（按票×日去重）
    out = out.groupby(["ts_code", "ann_date"], observed=True)["is_positive"].max().reset_index()
    return out


def forecast_rolling(events: pd.DataFrame, dates: list[str], *, warmup_days: int = 120) -> pd.DataFrame:
    """(ts_code, trade_date) -> (fc_pos, fc_all)：近 90 自然日的预告事件计数。

    用「股票 × 交易日」网格做滚动，再交给板块聚合——比逐日逐板块扫成员快两个数量级。
    """
    if events.empty or not dates:
        return pd.DataFrame(columns=["ts_code", "trade_date", "fc_pos", "fc_all"])

    lo = (pd.Timestamp(dates[0]) - pd.Timedelta(days=FORECAST_WINDOW_DAYS + warmup_days)).strftime("%Y-%m-%d")
    grid_dates = [d for d in dates]
    stocks = events["ts_code"].unique()

    grid = pd.MultiIndex.from_product([stocks, grid_dates], names=["ts_code", "trade_date"]).to_frame(index=False)
    grid["trade_date"] = pd.to_datetime(grid["trade_date"], format="%Y-%m-%d")
    ev = events.copy()
    ev["ann_date"] = pd.to_datetime(ev["ann_date"], format="%Y-%m-%d")
    ev = ev[(ev["ann_date"] >= pd.Timestamp(lo))]
    ev["fc_all"] = 1
    ev["fc_pos"] = ev["is_positive"].astype(int)

    daily = ev.rename(columns={"ann_date": "trade_date"})[["ts_code", "trade_date", "fc_pos", "fc_all"]]
    daily = daily.groupby(["ts_code", "trade_date"], observed=True).agg(
        fc_pos=("fc_pos", "sum"), fc_all=("fc_all", "sum")
    ).reset_index()

    merged = pd.merge(grid, daily, on=["ts_code", "trade_date"], how="left")
    merged[["fc_pos", "fc_all"]] = merged[["fc_pos", "fc_all"]].fillna(0)
    merged = merged.sort_values(["ts_code", "trade_date"], kind="mergesort")

    # 90 自然日滚动窗口（左闭右闭），按票分组
    rolled = (
        merged.set_index("trade_date")
        .groupby("ts_code", observed=True)[["fc_pos", "fc_all"]]
        .rolling(f"{FORECAST_WINDOW_DAYS}D", closed="both")
        .sum()
        .reset_index()
    )
    rolled["trade_date"] = rolled["trade_date"].dt.strftime("%Y-%m-%d")
    return rolled


# ------------------------------------------------------------------ 聚合
def _aggregate(merged: pd.DataFrame) -> pd.DataFrame:
    """个股截面 -> 板块截面（中位数 + 覆盖率）。"""
    merged = merged[merged["ts_code"].notna()].copy()

    # ocf/np：只统计净利润 > 0，且比值截断，防「负负得正」与极端值
    merged["ocf_np"] = np.where(
        merged["n_income_attr_p"] > 0,
        (merged["n_cashflow_act"] / merged["n_income_attr_p"]).clip(-RATIO_CLIP, RATIO_CLIP),
        np.nan,
    )

    g = merged.groupby(["trade_date", "board_id"], observed=True)
    out = g.agg(
        rev_yoy_med=("rev_yoy_calc", "median"),
        np_dedt_yoy_med=("np_yoy", "median"),
        rev_accel_med=("rev_accel", "median"),
        roe_ttm_med=("roe_yearly", "median"),
        ocf_np_ratio_med=("ocf_np", "median"),
        n_members=("ts_code", "size"),
        n_rev=("rev_yoy_calc", "count"),
        n_np=("np_yoy", "count"),
        n_roe=("roe_yearly", "count"),
        n_ocf=("ocf_np", "count"),
        fc_pos_sum=("fc_pos", "sum"),
        fc_all_sum=("fc_all", "sum"),
        n_fcst=("fc_all", "count"),
    ).reset_index()

    # 预告正面占比是**占比**，必须用「正面数/样本数」的加权口径；
    # 取个股 0/1 的中位数只会得到 0 或 1，是错的。
    out["forecast_pos_ratio"] = np.where(
        out["fc_all_sum"].fillna(0) > 0,
        out["fc_pos_sum"] / out["fc_all_sum"].replace(0, np.nan),
        np.nan,
    )

    for raw, cnt, floor in (
        ("rev_yoy_med", "n_rev", COVERAGE_FLOOR),
        ("np_dedt_yoy_med", "n_np", COVERAGE_FLOOR),
        ("rev_accel_med", "n_rev", COVERAGE_FLOOR),
        ("roe_ttm_med", "n_roe", COVERAGE_FLOOR),
        ("ocf_np_ratio_med", "n_ocf", COVERAGE_FLOOR),
    ):
        cov = out[cnt] / out["n_members"].replace(0, np.nan)
        out[f"{raw}_coverage"] = cov
        out.loc[cov < floor, raw] = np.nan
    out["forecast_coverage"] = out["n_fcst"] / out["n_members"].replace(0, np.nan)
    return out


def _attach_quantiles(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values(["board_id", "trade_date"]).reset_index(drop=True)
    grouped = df.groupby("board_id", observed=True)
    for raw, q in QUANTILE_MAP.items():
        if raw not in df.columns:
            df[q] = np.nan
            continue
        df[q] = grouped[raw].transform(
            lambda s: s.rolling(QUANTILE_WINDOW, min_periods=QUANTILE_MIN_PERIODS).rank(pct=True)
        )
    return df


# ------------------------------------------------------------------ 主流程
def compute_fundamental(start: str = START, end: str | None = None) -> dict[str, Any]:
    from ..sync.engine import SyncEngine

    calendar = SyncEngine().calendar()
    effective_end = clamp_end(end) or calendar[-1]
    trade_dates = [d for d in calendar if start <= d <= effective_end]
    if not trade_dates:
        return {"status": "no_calendar"}

    income = _load_income()
    indicator = _load_indicator()
    cashflow = _load_cashflow()
    if income.empty and indicator.empty and cashflow.empty:
        return {"status": "no_financial_data"}

    events = forecast_events()
    fc = forecast_rolling(events, trade_dates)

    years = sorted({int(d[:4]) for d in trade_dates})
    frames: list[pd.DataFrame] = []

    for year in years:
        dates_y = [d for d in trade_dates if d.startswith(str(year))]
        if not dates_y:
            continue

        # 该年出现过的股票（用成分长表反推，避免对全市场做无谓计算）
        member_frames = {}
        stocks: set[str] = set()
        for label, cfg in CALIBERS.items():
            long = _membership_long(dates_y, cfg["member_caliber"], drop_dead=True)
            member_frames[label] = long
            if not long.empty:
                stocks |= set(long["ts_code"].unique())
        if not stocks:
            continue

        grid = pd.MultiIndex.from_product([sorted(stocks), dates_y], names=["ts_code", "trade_date"]).to_frame(index=False)

        inc_state = (
            resolve_pit(income, grid, value_cols=["rev_yoy_calc", "rev_accel", "n_income_attr_p"],
                        max_age_days=MAX_FIN_AGE_DAYS)
            if not income.empty
            else grid.assign(rev_yoy_calc=np.nan, rev_accel=np.nan, n_income_attr_p=np.nan, end_date=None)
        )
        ind_state = resolve_pit(indicator, grid, value_cols=["or_yoy", "np_yoy", "roe_yearly", "accel_ind"],
                        max_age_days=MAX_FIN_AGE_DAYS) if not indicator.empty else grid.assign(or_yoy=np.nan, np_yoy=np.nan, roe_yearly=np.nan, accel_ind=np.nan)
        cf_state = resolve_pit(cashflow, grid, value_cols=["n_cashflow_act"],
                        max_age_days=MAX_FIN_AGE_DAYS) if not cashflow.empty else grid.assign(n_cashflow_act=np.nan)

        state = grid.copy()
        state = state.merge(inc_state[["ts_code", "trade_date", "rev_yoy_calc", "rev_accel",
                                       "n_income_attr_p", "end_date"]],
                            on=["ts_code", "trade_date"], how="left")
        state = state.merge(ind_state[["ts_code", "trade_date", "or_yoy", "np_yoy", "roe_yearly", "accel_ind"]],
                            on=["ts_code", "trade_date"], how="left")
        state = state.merge(cf_state[["ts_code", "trade_date", "n_cashflow_act"]],
                            on=["ts_code", "trade_date"], how="left")

        # 营收同比：优先 fin_income 自算，缺失回退 fin_indicator.or_yoy
        # （审计口径以自算为准，因为报告要能独立复现完全相同的数）
        state["rev_yoy_calc"] = state["rev_yoy_calc"].where(
            state["rev_yoy_calc"].notna(), state["or_yoy"]
        )
        # 加速度：优先用自算（fin_income 口径，与 rev_yoy 同源），缺失回退 fin_indicator 口径
        state["rev_accel"] = state["rev_accel"].where(state["rev_accel"].notna(), state["accel_ind"])

        if not fc.empty:
            state = state.merge(fc, on=["ts_code", "trade_date"], how="left")
        else:
            state["fc_pos"] = 0
            state["fc_all"] = 0

        for label, long in member_frames.items():
            if long.empty:
                continue
            merged = long.merge(
                state[["ts_code", "trade_date", "rev_yoy_calc", "np_yoy", "rev_accel",
                       "roe_yearly", "n_cashflow_act", "n_income_attr_p", "fc_pos", "fc_all"]],
                on=["ts_code", "trade_date"], how="left",
            )
            agg = _aggregate(merged)
            agg["caliber"] = label
            frames.append(agg)

    if not frames:
        return {"status": "no_data"}

    df = pd.concat(frames, ignore_index=True)
    boards = load_boards()
    names = {b.board_id: b.name for b in boards}
    levels = {b.board_id: b.level for b in boards}
    df = df[df["board_id"].isin(names)].copy()
    df["board_name"] = df["board_id"].map(names).fillna("")
    df["level"] = df["board_id"].map(levels).fillna("unknown")
    df = _attach_quantiles(df)

    df["source"] = "p6.board_fundamental"
    df["fetched_at"] = now_utc_iso()
    df["as_of_basis"] = (
        "pit=f_ann_date<=trade_date(or ann_date);same_end_date=latest_version;"
        f"quantile_window={QUANTILE_WINDOW};min_periods={QUANTILE_MIN_PERIODS};"
        f"coverage_floor={COVERAGE_FLOOR};ratio_clip={RATIO_CLIP}"
    )
    df["year"] = df["trade_date"].str[:4].astype(int)
    return {"status": "ok", "frame": df}


def build_fundamental(*, persist: bool = True, start: str = START, end: str | None = None) -> dict[str, Any]:
    meta = compute_fundamental(start=start, end=end)
    if meta.get("status") != "ok":
        return meta
    df: pd.DataFrame = meta["frame"]

    cols = [
        "trade_date", "board_id", "caliber", "level", "board_name",
        "rev_yoy_med", "np_dedt_yoy_med", "rev_accel_med", "roe_ttm_med",
        "ocf_np_ratio_med", "forecast_pos_ratio",
        "q_rev_yoy", "q_np_yoy", "q_rev_accel", "q_roe", "q_ocf", "q_fcst",
        "n_members", "rev_yoy_med_coverage", "np_dedt_yoy_med_coverage",
        "roe_ttm_med_coverage", "ocf_np_ratio_med_coverage", "forecast_coverage",
        "as_of_basis", "source", "fetched_at", "year",
    ]
    out = df[[c for c in cols if c in df.columns]].copy()

    if persist:
        for _year, chunk in out.groupby("year"):
            upsert_year_partition(
                chunk, "research", DATASET, pk=("trade_date", "board_id"), source="p6.board_fundamental"
            )
        prune_after(DATASET, "research", "trade_date", str(out["trade_date"].max()))

    coverage = {}
    for raw, q in QUANTILE_MAP.items():
        s = pd.to_numeric(out[raw], errors="coerce") if raw in out.columns else pd.Series(dtype=float)
        qs = pd.to_numeric(out[q], errors="coerce") if q in out.columns else pd.Series(dtype=float)
        coverage[raw] = {
            "rows": int(s.notna().sum()),
            "share": float(s.notna().mean()),
            "first": str(out.loc[s.notna(), "trade_date"].min()) if s.notna().any() else None,
            "quantile_first": str(out.loc[qs.notna(), "trade_date"].min()) if qs.notna().any() else None,
        }

    return {
        "status": "ok",
        "rows": int(len(out)),
        "boards": int(out["board_id"].nunique()),
        "dates": int(out["trade_date"].nunique()),
        "first_date": str(out["trade_date"].min()),
        "last_date": str(out["trade_date"].max()),
        "coverage": coverage,
        "by_group": {
            f"{c}/{lv}": int(n)
            for (c, lv), n in out.groupby(["caliber", "level"])["board_id"].nunique().items()
        },
    }
