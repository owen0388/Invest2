"""P5 新维度扩展（Layer 3 扩展表：``data/research/board_dimension``）。

只做**统计描述与分位**，不做方向预设——方向由任务 3 的诊断矩阵用 IS 段证据定。

四组维度
--------
========  ====================================================  ============
维度      原始量                                                数据源
========  ====================================================  ============
估值      pb 中位数（主口径）、ep_ttm = 1/pe_ttm 中位数（辅口径）  stock_daily_basic
          、dv_ratio 中位数（>0 过滤）
换手      turnover_rate 中位数                                   stock_daily_basic
拥挤      board_amount / market_amount（占比）、成员换手标准差      stock_daily / daily_basic
资金      net_mf / amount（主力净流入强度）、rzye / circ_mv        moneyflow / margin_detail
          、北向持股占比中位数                                  / hk_hold
========  ====================================================  ============

估值稳健化（P5 指令修订#4，必读）
----------------------------------
亏损股 ``pe_ttm`` 为空、微利股动辄几千倍，**直接用 pe_ttm 中位数会在不同周期跳变**。
因此：

* 主口径用 **pb 中位数**（全市场覆盖最稳）；
* 辅助口径用 **ep_ttm = 1/pe_ttm 的中位数**，且只取 ``pe_ttm > 0`` 的成员。取倒数后
  极端值被压向 0，分布连续，不会像 pe 那样被单只微利股拉爆；
* 两种口径**全程不混用**：``pb_med`` 与 ``ep_med`` 各自成列，各自算分位，报告里分开写；
* 为便于做「跳变检验」，额外保留 ``pe_med_raw``（**未过滤**的 pe_ttm 中位数）。
  它只用于对照展示，**不参与任何因子筛选**。

as-of 纪律
----------
估值、换手、资金全部按**当期成分截面**聚合（``_membership_long`` 给出每个交易日的
真实成分），绝不用最新成分回溯历史。分位统一
``rolling(250, min_periods=60).rank(pct=True)``，按 board_id 分组的时序分位。

融资维度（``margin_ratio`` / ``q_margin``）额外按 **T-1** 对齐：两融明细在
T+1 盘前才披露，T 日收盘时最新只能看到 T-1 的余额（``_lag_margin``）。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import prune_after, read_dataset, replace_year_partition, upsert_year_partition
from ..sync.engine import SyncEngine
from .boards import load_boards
from .breadth import CALIBERS, _membership_long
from .common import clamp_end
from .signals import QUANTILE_MIN_PERIODS, QUANTILE_WINDOW

logger = get_logger(__name__)

DATASET = "board_dimension"
START = "2019-06-03"  # 与 Layer 3 其余表同起点，给 250 日分位留足预热

# 输出列里的「原始量 -> 分位列」对照（报告与诊断矩阵都读这张表）
QUANTILE_MAP: dict[str, str] = {
    "pb_med": "q_pb",
    "ep_med": "q_ep",
    "dv_med": "q_dv",
    "turn_med": "q_turn",
    "amt_share": "q_amt_share",
    "turn_disp": "q_turn_disp",
    "mf_intensity": "q_mf",
    "margin_ratio": "q_margin",
    "hk_ratio": "q_hk",
}

# 单位换算：moneyflow 金额为万元，stock_daily.amount 为千元
QIAN_TO_WAN = 10.0
# margin_detail.rzye 为元，circ_mv 为万元
WAN_TO_YUAN = 10_000.0


# ------------------------------------------------------------------ 个股级数据
def _daily_basic_year(year: int) -> pd.DataFrame:
    df = read_dataset(
        "stock_daily_basic", "normalized",
        start=f"{year}-01-01", end=f"{year}-12-31", date_col="trade_date",
    )
    if df.empty:
        return df
    cols = ["trade_date", "ts_code", "pb", "pe_ttm", "dv_ratio", "turnover_rate", "circ_mv"]
    out = df[[c for c in cols if c in df.columns]].copy()
    for c in ("pb", "pe_ttm", "dv_ratio", "turnover_rate", "circ_mv"):
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    return out


def _amount_year(year: int) -> pd.DataFrame:
    df = read_dataset("stock_daily", "normalized", start=f"{year}-01-01", end=f"{year}-12-31", date_col="trade_date")
    if df.empty:
        return df
    out = df[["trade_date", "ts_code", "amount"]].copy()
    out["amount"] = pd.to_numeric(out["amount"], errors="coerce")
    return out


def _optional_year(dataset: str, year: int, cols: list[str]) -> pd.DataFrame:
    """可选数据集（P5 新增，可能尚未同步）——缺数据返回空表，不阻断。"""
    try:
        df = read_dataset(dataset, "normalized", start=f"{year}-01-01", end=f"{year}-12-31", date_col="trade_date")
    except Exception:  # noqa: BLE001 - 数据集尚未落地
        return pd.DataFrame(columns=["trade_date", "ts_code"])
    if df.empty:
        return pd.DataFrame(columns=["trade_date", "ts_code"])
    keep = ["trade_date", "ts_code"] + [c for c in cols if c in df.columns]
    out = df[keep].copy()
    for c in cols:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    return out


def _stock_frame(year: int) -> tuple[pd.DataFrame, dict[str, bool]]:
    """把当年所有个股级字段拼成一张表，并返回各维度是否有数据。"""
    base = _daily_basic_year(year)
    if base.empty:
        return base, {}
    amt = _amount_year(year)
    if not amt.empty:
        base = base.merge(amt, on=["trade_date", "ts_code"], how="left")
    else:
        base["amount"] = np.nan

    mf = _optional_year("moneyflow", year, ["net_mf_amount"])
    has_mf = not mf.empty and "net_mf_amount" in mf.columns
    if has_mf:
        base = base.merge(mf, on=["trade_date", "ts_code"], how="left")
    else:
        base["net_mf_amount"] = np.nan

    mg = _optional_year("margin_detail", year, ["rzye"])
    has_mg = not mg.empty and "rzye" in mg.columns
    if has_mg:
        base = base.merge(mg, on=["trade_date", "ts_code"], how="left")
    else:
        base["rzye"] = np.nan

    hk = _optional_year("hk_hold", year, ["ratio"])
    has_hk = not hk.empty and "ratio" in hk.columns
    if has_hk:
        base = base.merge(hk, on=["trade_date", "ts_code"], how="left")
    else:
        base["ratio"] = np.nan

    available = {"valuation": True, "turnover": True, "crowding": "amount" in base.columns,
                 "moneyflow": bool(has_mf), "margin": bool(has_mg), "hk_hold": bool(has_hk)}
    return base, available


# ------------------------------------------------------------------ 聚合
def _aggregate(merged: pd.DataFrame) -> pd.DataFrame:
    """个股截面 -> 板块截面。全部用「有效成员」口径聚合。"""
    merged = merged[merged["ts_code"].notna()]
    # 估值稳健口径：pb>0 才参与；pe_ttm>0 才取倒数
    merged["pb_ok"] = merged["pb"].where(merged["pb"] > 0)
    merged["ep"] = np.where(merged["pe_ttm"] > 0, 1.0 / merged["pe_ttm"], np.nan)
    merged["dv_ok"] = merged["dv_ratio"].where(merged["dv_ratio"] > 0)
    merged["amt_wan"] = merged["amount"] / QIAN_TO_WAN
    merged["circ_yuan"] = merged["circ_mv"] * WAN_TO_YUAN

    g = merged.groupby(["trade_date", "board_id"], observed=True)
    out = g.agg(
        pb_med=("pb_ok", "median"),
        pe_med_raw=("pe_ttm", "median"),
        ep_med=("ep", "median"),
        dv_med=("dv_ok", "median"),
        turn_med=("turnover_rate", "median"),
        turn_disp=("turnover_rate", "std"),
        n_members=("ts_code", "size"),
        n_pb=("pb_ok", "count"),
        n_ep=("ep", "count"),
        amt_wan=("amt_wan", "sum"),
        circ_yuan=("circ_yuan", "sum"),
        mf_wan=("net_mf_amount", "sum"),
        rzye_yuan=("rzye", "sum"),
        hk_ratio=("ratio", "median"),
        n_mf=("net_mf_amount", "count"),
        n_margin=("rzye", "count"),
        n_hk=("ratio", "count"),
    ).reset_index()

    denom_amt = out["amt_wan"].replace(0, np.nan)
    out["mf_intensity"] = out["mf_wan"] / denom_amt
    out["margin_ratio"] = out["rzye_yuan"] / out["circ_yuan"].replace(0, np.nan)
    # 覆盖率：用于判断某一维度当天是否真的可算（成员太少时置空，不硬填）
    out["pb_coverage"] = out["n_pb"] / out["n_members"].replace(0, np.nan)
    out["ep_coverage"] = out["n_ep"] / out["n_members"].replace(0, np.nan)
    out["mf_coverage"] = out["n_mf"] / out["n_members"].replace(0, np.nan)
    out["margin_coverage"] = out["n_margin"] / out["n_members"].replace(0, np.nan)
    out["hk_coverage"] = out["n_hk"] / out["n_members"].replace(0, np.nan)

    # 覆盖率过低视为该维度当日不可用（避免用 3 只票的中位数代表整个板块）
    for raw, cov, floor in (
        ("pb_med", "pb_coverage", 0.3),
        ("ep_med", "ep_coverage", 0.3),
        ("mf_intensity", "mf_coverage", 0.3),
        ("margin_ratio", "margin_coverage", 0.1),
        ("hk_ratio", "hk_coverage", 0.1),
    ):
        out.loc[out[cov] < floor, raw] = np.nan
    return out


def _lag_margin(df: pd.DataFrame, lag: int = 1) -> pd.DataFrame:
    """把融资余额口径回退 ``lag`` 个交易日（默认 1）。

    ``margin_detail`` 的两融明细在实盘是 **T+1 盘前**才披露的：T 日收盘后拿不到 T 日
    的融资余额。旧实现把当日 ``rzye`` 直接并进 T 日截面，等于用了一个当天还不存在的数，
    ``q_margin``（融资分位）以及驾驶舱的「融资分位偏高」判定都建立在这个未来函数上。

    滞后放在**聚合之后、分位之前**，只对 ``margin_ratio`` 与 ``margin_coverage`` 做
    per-board ``shift``：

    * 分子分母同为 T-1，比值口径自洽（不是「T-1 融资额 / T 市值」的错配）；
    * 分位窗口仍是完整 250 日，只是整体错后一天，不会把首日切成 NaN。

    这里刻意只动融资维度：``moneyflow`` / ``hk_hold`` 也有披露时点问题，但改动会连带
    驾驶舱「资金派发」与北向判定一起位移，属于独立口径决策，不在本次范围内。
    """
    if lag <= 0 or "margin_ratio" not in df.columns:
        return df
    df = df.sort_values(["board_id", "trade_date"]).reset_index(drop=True)
    for col in ("margin_ratio", "margin_coverage"):
        if col not in df.columns:
            continue
        # 先 ffill 再 shift：两融明细遇到周末/延迟披露会在中间留空洞，
        # 直接按行 shift 会把 NaN 也一起挪过来，等于最近几天全空。
        # 实盘语义是「T 日能看到的最新一期」，也就是 T-1 及更早的最后一个已知值。
        filled = df.groupby("board_id", observed=True)[col].ffill()
        df[col] = filled.groupby(df["board_id"], observed=True).shift(lag)
    return df


def _attach_quantiles(df: pd.DataFrame) -> pd.DataFrame:
    """按 board_id 分组的时序分位（扩张窗口，min_periods=60）。"""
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
def compute_dimensions(start: str = START, end: str | None = None) -> dict[str, Any]:
    from ..sync.engine import SyncEngine as _Eng  # 局部导入，避免循环

    calendar = _Eng().calendar()
    effective_end = clamp_end(end) or calendar[-1]
    trade_dates = [d for d in calendar if start <= d <= effective_end]
    if not trade_dates:
        return {"status": "no_calendar"}

    years = sorted({int(d[:4]) for d in trade_dates})
    frames: list[pd.DataFrame] = []
    avail_flags: dict[str, bool] = {}
    for year in years:
        dates_y = [d for d in trade_dates if d.startswith(str(year))]
        stock, available = _stock_frame(year)
        if stock.empty or not dates_y:
            continue
        for key, flag in available.items():
            avail_flags[key] = avail_flags.get(key, True) and bool(flag)
        # 全市场成交额（分母）：所有有成交的个股求和
        market_amt = (
            stock.groupby("trade_date", observed=True)["amount"].sum().rename("market_amt").reset_index()
        )
        market_amt["market_amt"] = market_amt["market_amt"] / QIAN_TO_WAN

        for label, cfg in CALIBERS.items():
            long = _membership_long(dates_y, cfg["member_caliber"], drop_dead=True)
            if long.empty:
                continue
            merged = long.merge(stock, on=["trade_date", "ts_code"], how="left")
            agg = _aggregate(merged)
            if agg.empty:
                continue
            agg = agg.merge(market_amt, on="trade_date", how="left")
            agg["amt_share"] = agg["amt_wan"] / agg["market_amt"].replace(0, np.nan)
            agg["caliber"] = label
            frames.append(agg)

    if not frames:
        return {"status": "no_data"}

    df = pd.concat(frames, ignore_index=True)
    # 板块名与层级
    names = {b.board_id: b.name for b in load_boards()}
    levels = {b.board_id: b.level for b in load_boards()}
    df["board_name"] = df["board_id"].map(names).fillna("")
    df["level"] = df["board_id"].map(levels).fillna("unknown")
    df = df[df["board_id"].isin(names)]
    # 融资余额按 T-1 披露口径回退，再做时序分位（两融明细 T+1 盘前才有）
    df = _lag_margin(df)
    df = _attach_quantiles(df)

    df["source"] = "p5.board_dimension"
    df["fetched_at"] = now_utc_iso()
    df["as_of_basis"] = (
        f"members=as_of_snapshot;quantile_window={QUANTILE_WINDOW};"
        f"min_periods={QUANTILE_MIN_PERIODS};pb>0;pe_ttm>0->ep=1/pe_ttm;dv>0;"
        f"margin=lag1_trading_day"
    )
    df["year"] = df["trade_date"].str[:4].astype(int)

    return {"status": "ok", "frame": df, "available": avail_flags}


DIMENSION_WARMUP_DAYS = 340


def refresh_dimension_days(days: list[str], *, persist: bool = True) -> dict[str, Any]:
    """只重算**指定交易日**的维度行，历史行原样不动。

    为什么不能「只算这一天」：`q_*` 是 ``rolling(250, min_periods=60).rank`` 的时序分位，
    单日计算等于窗口里只有一天，分位会变成 1.0。所以必须带够前置窗口一起算
    （往前取 ``DIMENSION_WARMUP_DAYS`` 个交易日），**但只落盘调用方指定的日期**——
    否则窗口起始处那些天会因为「窗口被截断」而被写成错误分位，把历史改坏。
    """
    from ..sync.engine import SyncEngine as _Eng

    calendar = [d for d in _Eng().calendar()]
    if not calendar:
        return {"status": "no_calendar"}
    wanted = sorted({str(d) for d in days if str(d) in calendar})
    if not wanted:
        return {"status": "no_trading_day", "days": days}

    i0 = calendar.index(wanted[0])
    warm_start = calendar[max(0, i0 - DIMENSION_WARMUP_DAYS)]
    meta = compute_dimensions(start=warm_start, end=wanted[-1])
    if meta.get("status") != "ok":
        return meta

    df: pd.DataFrame = meta["frame"]
    out = df[df["trade_date"].isin(wanted)].copy()
    if out.empty:
        return {"status": "empty", "days": wanted}

    if persist and not out.empty:
        for year, chunk in out.groupby("year"):
            upsert_year_partition(
                chunk, "research", DATASET, pk=("trade_date", "board_id"),
                source="p5.board_dimension",
            )
    return {
        "status": "ok",
        "days": wanted,
        "rows": int(len(out)),
        "boards": int(out["board_id"].nunique()),
        "q_pb_notna": int(out["q_pb"].notna().sum()) if "q_pb" in out.columns else 0,
        "warm_start": warm_start,
    }


def build_dimensions(*, persist: bool = True, start: str = START, end: str | None = None) -> dict[str, Any]:
    meta = compute_dimensions(start=start, end=end)
    if meta.get("status") != "ok":
        return meta
    df: pd.DataFrame = meta["frame"]

    cols = [
        "trade_date", "board_id", "caliber", "level", "board_name",
        "pb_med", "ep_med", "pe_med_raw", "dv_med", "turn_med", "turn_disp",
        "amt_share", "mf_intensity", "margin_ratio", "hk_ratio",
        "q_pb", "q_ep", "q_dv", "q_turn", "q_amt_share", "q_turn_disp",
        "q_mf", "q_margin", "q_hk",
        "n_members", "pb_coverage", "ep_coverage", "mf_coverage", "margin_coverage", "hk_coverage",
        "as_of_basis", "source", "fetched_at", "year",
    ]
    out = df[[c for c in cols if c in df.columns]].copy()

    if persist:
        # 全历史重建时用**整分区替换**，不用 upsert：
        # upsert 只按主键覆盖，本次不再产出的板块（例如已从申万行业表移除的
        # sw:801011.SI）会作为幽灵行永久留在分区里，进而让 composite / 榜单
        # 出现 level='unknown' 的板块，横截面分位也被它带偏。
        # 只有「从数据集起点开始、且覆盖到年末」的年份才敢整年替换；
        # 部分窗口（start/end 落在年中）仍走 upsert，避免误删同年后半段。
        full_from_start = start <= START
        for year, chunk in out.groupby("year"):
            covers_year_end = end is None or str(end) >= f"{year}-12-31"
            if full_from_start and covers_year_end:
                replace_year_partition(
                    chunk, "research", DATASET, pk=("trade_date", "board_id"),
                    source="p5.board_dimension",
                )
            else:
                upsert_year_partition(
                    chunk, "research", DATASET, pk=("trade_date", "board_id"),
                    source="p5.board_dimension",
                )
        prune_after(DATASET, "research", "trade_date", str(out["trade_date"].max()))

    stats = {}
    for raw, q in QUANTILE_MAP.items():
        stats[raw] = {
            "rows": int(out[raw].notna().sum()) if raw in out.columns else 0,
            "first": str(out.loc[out[raw].notna(), "trade_date"].min()) if out.get(raw) is not None and out[raw].notna().any() else None,
        }
    return {
        "status": "ok",
        "rows": int(len(out)),
        "boards": int(out["board_id"].nunique()),
        "dates": int(out["trade_date"].nunique()),
        "first_date": str(out["trade_date"].min()),
        "last_date": str(out["trade_date"].max()),
        "available": meta.get("available", {}),
        "coverage": stats,
        "by_group": {
            f"{c}/{lv}": int(n)
            for (c, lv), n in out.groupby(["caliber", "level"])["board_id"].nunique().items()
        },
    }
