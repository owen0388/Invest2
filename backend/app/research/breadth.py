"""板块广度（Layer 3：``data/research/board_breadth``）。

两套口径严格隔离（P2 指令第 3 节任务 3）：

* ``csi_exact``：中证行业逐期真实权重成分，精确；
* ``sw_upper_bound``：申万 ``in_date`` 单端过滤 + 剔除已退市/ST，**强制标注上界**。

两者不合并、不取平均，靠 ``caliber`` 字段区分；同一 ``board_id`` 不会同时出现在两套口径下。

个股价格统一用 Layer 2 的 ``close_bwd``（后复权），避免除权造成的假跌破。
"""

from __future__ import annotations

from typing import Any, Iterator

import numpy as np
import pandas as pd
from sqlalchemy import select

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import prune_after, read_dataset, upsert_year_partition
from ..db.models import DelistInfo, StInterval
from ..db.sqlite import session_scope
from .boards import CSI_MEMBER_CALIBER, SW_MEMBER_CALIBER, load_boards
from .common import clamp_end
from .members import csi_weight_frames, sw_members_asof

logger = get_logger(__name__)

DATASET = "board_breadth"

# 广度口径（对外标签） -> 板块主表里的 caliber（csi / sw）
CALIBERS: dict[str, dict[str, str]] = {
    "csi_exact": {"board_caliber": "csi", "member_caliber": CSI_MEMBER_CALIBER},
    "sw_upper_bound": {"board_caliber": "sw", "member_caliber": SW_MEMBER_CALIBER},
}


# ------------------------------------------------------------------ 过滤器
def _filter_maps() -> tuple[dict[str, str], dict[str, list[tuple[str, str]]]]:
    with session_scope() as session:
        delist = {str(c): str(d) for c, d in session.execute(select(DelistInfo.ts_code, DelistInfo.delist_date)).all()}
        rows = session.execute(
            select(StInterval.ts_code, StInterval.start_date, StInterval.end_date, StInterval.is_st)
        ).all()
    st_map: dict[str, list[tuple[str, str]]] = {}
    for ts_code, start, end, is_st in rows:
        if is_st:
            st_map.setdefault(str(ts_code), []).append((str(start), str(end)))
    return delist, st_map


def _is_st_on(st_map: dict[str, list[tuple[str, str]]], ts_code: str, day: str) -> bool:
    for start, end in st_map.get(ts_code, []):
        if start <= day and (end == "unknown" or end > day):
            return True
    return False


def _drop_dead_members(df: pd.DataFrame) -> pd.DataFrame:
    """剔除「当日已退市」的成员。

    ``_membership_long`` 是成分长表的公共出口（广度、维度、基本面都走它）。
    旧实现只在 ``compute_breadth`` 内部做退市过滤，其余调用方拿到的是含退市股的成分；
    再叠加 ``resolve_pit`` 的无限期向后 as-of，退市股的最后一份财报会被永久延续到今天。
    """
    if df.empty or "trade_date" not in df.columns:
        return df
    delist_map, _ = _filter_maps()
    if not delist_map:
        return df
    asof = df["trade_date"].astype(str)
    dead = df["ts_code"].map(lambda c: delist_map.get(str(c), "unknown")).fillna("unknown")
    alive = (dead == "unknown") | (dead == "") | (dead > asof)
    return df[alive].reset_index(drop=True)


# -------------------------------------------------------------- 个股指标
def stock_indicators(year: int) -> pd.DataFrame:
    """计算某年每个交易日的个股广度输入（含前一年尾巴以满足 60 日窗口）。"""
    lookback_start = f"{year - 1}-06-01"
    px = read_dataset("stock_daily_bwd", "normalized", start=lookback_start, end=f"{year}-12-31", date_col="trade_date")
    if px.empty:
        return pd.DataFrame()
    px = px[["ts_code", "trade_date", "close_bwd"]].copy()
    px["close_bwd"] = pd.to_numeric(px["close_bwd"], errors="coerce")
    px = px.dropna().sort_values(["ts_code", "trade_date"])

    grouped = px.groupby("ts_code", group_keys=False)
    px["ret1"] = grouped["close_bwd"].pct_change()
    px["ma20"] = grouped["close_bwd"].transform(lambda s: s.rolling(20).mean())
    px["ma60"] = grouped["close_bwd"].transform(lambda s: s.rolling(60).mean())
    px["max20"] = grouped["close_bwd"].transform(lambda s: s.rolling(20).max())
    px["max60"] = grouped["close_bwd"].transform(lambda s: s.rolling(60).max())

    px["above_ma20"] = px["close_bwd"] > px["ma20"]
    px["above_ma60"] = px["close_bwd"] > px["ma60"]
    px["high20"] = px["close_bwd"] >= px["max20"]
    px["high60"] = px["close_bwd"] >= px["max60"]

    keep = px[px["trade_date"].str[:4] == str(year)]
    return keep[["ts_code", "trade_date", "ret1", "above_ma20", "above_ma60", "high20", "high60"]]


# ------------------------------------------------------------ 成分长表
def _membership_long(dates: list[str], caliber: str, *, drop_dead: bool = False) -> pd.DataFrame:
    """某口径下逐日的成分长表（``trade_date / board_id / ts_code``）。

    ``drop_dead=True`` 时额外剔除「当日已退市」与「已移出行业（out_date）」的成员。
    广度层自己要做 ST/退市过滤并保留 ``raw_member_count`` 诊断列，所以默认 False；
    维度层、基本面层没有这层后处理，必须显式传 True——否则退市股的最后一份财报
    会被 ``resolve_pit`` 的 backward as-of 永久延续到今天。
    """
    if caliber == CSI_MEMBER_CALIBER:
        weights = csi_weight_frames()
        if weights.empty:
            return pd.DataFrame(columns=["trade_date", "board_id", "ts_code"])
        snap_dates = np.array(sorted(weights["trade_date"].unique()))
        mapping = pd.DataFrame({"trade_date": dates})
        # 每个交易日取「≤ 该日的最近一期」权重截面
        mapping["snapshot_date"] = mapping["trade_date"].map(
            lambda d: snap_dates[snap_dates.searchsorted(d, side="right") - 1] if (snap_dates <= d).any() else None
        )
        mapping = mapping.dropna(subset=["snapshot_date"])
        long = mapping.merge(
            weights.rename(columns={"trade_date": "snapshot_date"})[["snapshot_date", "board_id", "con_code"]],
            on="snapshot_date",
            how="inner",
        )
        long = long.rename(columns={"con_code": "ts_code"})[["trade_date", "board_id", "ts_code"]]
        return _drop_dead_members(long) if drop_dead else long

    if caliber == SW_MEMBER_CALIBER:
        from ..db.lake import read_dimension

        member = read_dimension("sw_member_raw")
        if member.empty:
            return pd.DataFrame(columns=["trade_date", "board_id", "ts_code"])

        # 一只股票同时属于一个 L1 和一个 L2，因此按层级各展开一份（P4 新增 L2 广度）。
        # 只保留 board_master 里已登记的板块，避免造出「无分类的孤儿板块」。
        allowed = {b.board_id for b in load_boards("sw")}
        cols = [c for c in ("ts_code", "l1_code", "l2_code", "in_date", "out_date") if c in member.columns]
        base = member[cols].copy()
        base["in_date"] = base["in_date"].astype(str).str.replace("-", "").str.slice(0, 8)
        long_parts = []
        for col in ("l1_code", "l2_code"):
            if col not in base.columns:
                continue
            keep_cols = [c for c in ("ts_code", "in_date", "out_date", col) if c in base.columns]
            part = base[keep_cols].dropna(subset=[col]).copy()
            part["board_id"] = "sw:" + part[col].astype(str)
            long_parts.append(part)
        if not long_parts:
            return pd.DataFrame(columns=["trade_date", "board_id", "ts_code"])
        stacked = pd.concat(long_parts, ignore_index=True)
        if allowed:
            stacked = stacked[stacked["board_id"].isin(allowed)]

        frames = []
        for day in dates:
            iso = day.replace("-", "")
            sub = stacked[stacked["in_date"] <= iso]
            if drop_dead and "out_date" in sub.columns:
                # 移出行业（out_date）之后不再属于该板块。旧实现只按 in_date 单端过滤，
                # 已调出行业的股票会永久留在成分里，把中位数与覆盖率一起拖偏。
                out = sub["out_date"].astype(str).str.replace("-", "").str.slice(0, 8)
                alive = out.isna() | (out == "") | (out == "nan") | (out > iso)
                sub = sub[alive]
            sub = sub[["board_id", "ts_code"]].assign(trade_date=day)
            frames.append(sub)
        if not frames:
            return pd.DataFrame(columns=["trade_date", "board_id", "ts_code"])
        combined = pd.concat(frames, ignore_index=True)
        return _drop_dead_members(combined) if drop_dead else combined

    raise ValueError(f"unknown caliber: {caliber}")


# ------------------------------------------------------------------ 主流程
def compute_breadth(caliber: str, start: str = "2020-01-02", end: str | None = None) -> dict[str, Any]:
    label = caliber if caliber in CALIBERS else ("csi_exact" if caliber == "csi" else "sw_upper_bound")
    board_caliber = CALIBERS[label]["board_caliber"]
    member_caliber = CALIBERS[label]["member_caliber"]
    boards = load_boards(board_caliber)
    if not boards:
        return {"status": "no_board", "caliber": caliber}
    name_map = {b.board_id: b.name for b in boards}
    valid_boards = set(name_map)
    upper_bound = label == "sw_upper_bound"

    from ..sync.engine import SyncEngine

    calendar = SyncEngine().calendar()
    # 统一锚点（与 board_trend 同一口径）：禁止未来日历日进入研究层
    effective_end = clamp_end(end) or calendar[-1]
    trade_dates = [d for d in calendar if start <= d <= effective_end]
    if not trade_dates:
        return {"status": "no_calendar", "caliber": caliber}

    delist_map, st_map = _filter_maps()
    # ST 区间展开为 (代码, 交易日) 集合，避免逐行判断
    cal_index = {d: i for i, d in enumerate(calendar)}
    st_pairs: set[tuple[str, str]] = set()
    for code, intervals in st_map.items():
        for start_d, end_d in intervals:
            lo = cal_index.get(start_d, 0)
            hi = cal_index.get(end_d, len(calendar)) if end_d != "unknown" else len(calendar)
            for day in calendar[lo:hi]:
                st_pairs.add((code, day))
    years = sorted({int(d[:4]) for d in trade_dates})
    written = 0
    stats: list[dict[str, Any]] = []

    for year in years:
        dates_y = [d for d in trade_dates if d.startswith(str(year))]
        ind = stock_indicators(year)
        if ind.empty or not dates_y:
            continue
        long = _membership_long(dates_y, member_caliber)
        long = long[long["board_id"].isin(valid_boards)]
        if long.empty:
            continue

        merged = long.merge(ind, on=["trade_date", "ts_code"], how="left")
        merged["has_price"] = merged["ret1"].notna() | merged["above_ma20"].notna()

        # 退市过滤：退市日 <= 当日 视为已不在市
        delist_series = merged["ts_code"].map(lambda c: delist_map.get(c, "unknown")).fillna("unknown")
        delist_ok = (delist_series == "unknown") | (delist_series == "") | (delist_series > merged["trade_date"])

        # ST 过滤：把区间展开成 (代码, 交易日) 集合后一次性判定
        st_hit = pd.Series(
            [
                (code, day) in st_pairs
                for code, day in zip(merged["ts_code"].to_numpy(), merged["trade_date"].to_numpy())
            ],
            index=merged.index,
        )
        merged["is_valid"] = (~st_hit) & delist_ok
        merged["vc"] = merged["is_valid"] & merged["has_price"]
        merged["up"] = (merged["ret1"] > 0) & merged["vc"]
        merged["h20"] = merged["high20"].fillna(False).astype(bool) & merged["vc"]
        merged["h60"] = merged["high60"].fillna(False).astype(bool) & merged["vc"]
        merged["a20"] = merged["above_ma20"].fillna(False).astype(bool) & merged["vc"]
        merged["a60"] = merged["above_ma60"].fillna(False).astype(bool) & merged["vc"]

        grouped = merged.groupby(["trade_date", "board_id"], observed=True)
        out = grouped.agg(
            raw_member_count=("ts_code", "size"),
            valid_member_count=("vc", "sum"),
            up_cnt=("up", "sum"),
            h20_cnt=("h20", "sum"),
            h60_cnt=("h60", "sum"),
            a20_cnt=("a20", "sum"),
            a60_cnt=("a60", "sum"),
        ).reset_index()

        median_ret = (
            merged[merged["vc"]]
            .groupby(["trade_date", "board_id"], observed=True)["ret1"]
            .median()
            .rename("median_ret")
            .reset_index()
        )
        out = out.merge(median_ret, on=["trade_date", "board_id"], how="left")
        denom = out["valid_member_count"].replace(0, np.nan)
        out["up_ratio"] = out["up_cnt"] / denom
        out["new_high_20_ratio"] = out["h20_cnt"] / denom
        out["new_high_60_ratio"] = out["h60_cnt"] / denom
        out["above_ma20_ratio"] = out["a20_cnt"] / denom
        out["above_ma60_ratio"] = out["a60_cnt"] / denom
        out = out.drop(columns=["up_cnt", "h20_cnt", "h60_cnt", "a20_cnt", "a60_cnt"])
        out = out.sort_values(["trade_date", "board_id"]).reset_index(drop=True)

        out["caliber"] = label
        out["board_name"] = out["board_id"].map(name_map)
        out["upper_bound"] = upper_bound
        out["source"] = "p2.breadth." + caliber
        out["year"] = year
        out["fetched_at"] = now_utc_iso()
        upsert_year_partition(out, "research", DATASET, pk=("trade_date", "board_id", "caliber"), source="p2.breadth")
        written += len(out)
        stats.append(
            {
                "year": year,
                "rows": int(len(out)),
                "avg_valid_members": float(out["valid_member_count"].mean()),
            }
        )

    pruned = prune_after(DATASET, "research", "trade_date", effective_end)
    return {
        "status": "ok",
        "caliber": label,
        "boards": len(boards),
        "rows": written,
        "years": stats,
        "upper_bound": upper_bound,
        "end_date": effective_end,
        "pruned_rows": pruned,
    }
