"""W-buffer 状态判定（只读解释器，不含任何新规则）。

W-buffer 的进入/退出规则在 P6 已预注册并锁定：

* 只有排进 **Top 2** 才允许新进；
* 已持仓的板块只有跌出 **Top 5** 才卖出；
* 持仓上限 3，空余名额按排名补齐。

本模块只做一件事：把「当前排名 + 上期持仓」翻译成可展示的区间状态。
不引入任何新阈值，也不重新模拟持仓序列——持仓直接取 P6 落盘的 W-buffer 明细。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from ..db.lake import read_dataset

ENTRY_TOP = 2
EXIT_TOP = 5
ENTRY_RATIO = 0.20
EXIT_RATIO = 0.50


def pool_cutoffs(pool_size: int) -> tuple[int, int]:
    """按板块池容量缩放进出场名次阈值。

    * 中证一级（10 选 3）等小池（<=15）保持预注册的 Top 2 进 / Top 5 出；
    * 申万一级（31）/ 二级（124）等大池按同比例（前 20% 进 / 前 50% 出）缩放，
      避免在 124 个二级行业里强行套 Top 2（前 1.6%）。
    """
    n = int(pool_size or 0)
    if n <= 15:
        return ENTRY_TOP, EXIT_TOP
    entry = max(ENTRY_TOP, int(round(n * ENTRY_RATIO)))
    exit_ = max(EXIT_TOP, int(round(n * EXIT_RATIO)))
    return entry, exit_

ZONE_ENTRY = "Top2 进场区"
ZONE_HOLD = "持仓区"
ZONE_EXIT = "Top5 出场区"
ZONE_WATCH = "观望"

POOL_GROUP = "W-buffer"


# 一个交易日至少要有这么多板块的行情，才算「当日数据已完整发布」。
# 全库 175 个板块；留 5 个的余量给停牌/停更。低于这个数说明上游（尤其 sw_daily）
# 还没发布完，拿它当锚点会得出「今天只有 11 个板块」这种残缺结论。
MIN_BOARDS_FOR_COMPLETE_DAY = 170


def board_coverage() -> pd.Series:
    """每个交易日的板块数量（board_trend 口径）。"""
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    if trend.empty:
        return pd.Series(dtype=int)
    return trend.groupby(trend["trade_date"].astype(str))["board_id"].nunique()


def latest_complete_day(prefer: str | None = None) -> tuple[str | None, dict]:
    """最近一个「数据完整」的交易日。

    上游指数（尤其 ``sw_daily``）常在收盘后几小时才发布当天数据，
    期间 ``board_trend`` 只会写进少数板块。展示层若直接取 max(trade_date)，
    就会把一个残缺日当成今天——所以这里显式跳过不完整的日子。
    """
    cov = board_coverage()
    if cov.empty:
        return None, {"reason": "empty_board_trend"}
    complete = sorted([d for d, n in cov.items() if int(n) >= MIN_BOARDS_FOR_COMPLETE_DAY])
    latest = str(cov.index.max())
    if not complete:
        return latest, {"reason": "no_complete_day", "coverage": int(cov.loc[latest])}
    day = complete[-1]
    if prefer and prefer <= day:
        day = prefer if int(cov.get(prefer, 0)) >= MIN_BOARDS_FOR_COMPLETE_DAY else day
    return day, {
        "boards": int(cov.loc[day]),
        "latest_raw": latest,
        "latest_raw_boards": int(cov.loc[latest]),
        "partial_day_skipped": latest != day,
    }


def load_periods() -> pd.DataFrame:
    df = read_dataset("p6_turnover_periods", "findings", date_col="rebalance_date")
    if df.empty:
        return df
    df = df[df["group"] == POOL_GROUP].copy()
    df["rebalance_date"] = df["rebalance_date"].astype(str)
    return df.sort_values("rebalance_date")


def latest_period(day: str | None = None) -> dict[str, Any]:
    p = load_periods()
    if p.empty:
        return {}
    if day:
        p = p[p["rebalance_date"] <= day]
    if p.empty:
        return {}
    row = p.iloc[-1]
    held = [b for b in str(row.get("selected", "")).split(",") if b]
    return {
        "rebalance_date": str(row["rebalance_date"]),
        "next_date": str(row.get("next_date", "")),
        "holdings": held,
        "turnover": float(row["turnover"]) if pd.notna(row.get("turnover")) else None,
        "segment": str(row.get("segment", "")),
    }


def pool_status(board: pd.DataFrame, day: str) -> pd.DataFrame:
    """给板块榜追加 ``pool_rank`` / ``zone_status`` / ``weeks_in_pool`` 等展示列。"""
    if board.empty:
        return board
    out = board.copy()
    out["pool_rank"] = (
        out.groupby(["caliber", "level"], observed=True)["strength_pct"]
        .rank(ascending=False, method="min")
    )
    out["pool_size"] = out.groupby(["caliber", "level"], observed=True)["strength_pct"].transform("size")

    lp = latest_period(day)
    held = set(lp.get("holdings") or [])
    out["in_pool"] = out["board_id"].isin(held)

    def _zone(row: pd.Series) -> str:
        rank = row["pool_rank"]
        if pd.isna(rank):
            return ZONE_WATCH
        entry_top, exit_top = pool_cutoffs(int(row["pool_size"]))
        if row["in_pool"]:
            return ZONE_HOLD if rank <= exit_top else ZONE_EXIT
        return ZONE_ENTRY if rank <= entry_top else ZONE_WATCH

    out["zone_status"] = out.apply(_zone, axis=1)
    weeks = _weeks_in_pool(day)
    out["weeks_in_pool"] = out["board_id"].map(weeks).fillna(0).astype(int)
    out["pool_as_of"] = lp.get("rebalance_date", "")
    out["pool_next"] = lp.get("next_date", "")
    return out


def _weeks_in_pool(day: str) -> dict[str, int]:
    """连续在池周数：从最近一期往回数，该板块连续出现在 selected 里的次数。"""
    p = load_periods()
    if p.empty:
        return {}
    p = p[p["rebalance_date"] <= day]
    if p.empty:
        return {}
    seq = [{b for b in str(s).split(",") if b} for s in p["selected"].tolist()]

    counts: dict[str, int] = {}
    for board in seq[-1]:
        n = 0
        for s in reversed(seq):
            if board in s:
                n += 1
            else:
                break
        counts[board] = n
    return counts


def pool_track(board_id: str, *, limit: int = 52) -> list[dict[str, Any]]:
    """某板块最近的在池轨迹（供详情页画进出时间线）。"""
    p = load_periods()
    if p.empty:
        return []
    p = p.tail(limit)
    rows: list[dict[str, Any]] = []
    for row in p.itertuples(index=False):
        boards = [b for b in str(row.selected).split(",") if b]
        rows.append({
            "rebalance_date": str(row.rebalance_date),
            "in_pool": board_id in boards,
            "turnover": float(row.turnover) if pd.notna(row.turnover) else None,
            "segment": str(row.segment),
            "oos_label": "BURNED_OOS" if str(row.segment) == "BURNED_OOS" else "",
        })
    return rows
