"""板块成员：中证精确历史成分（``csi_exact``）与申万快照/近似成分（``sw_snapshot``）。

两套口径的成员来源根本不同，**禁止混算**：

* ``csi_exact``：``csi_industry_weight`` 是逐期（月频）发布的真实权重，取「最近一期
  截面」即当月成分，精确可回溯。
* ``sw_snapshot``：申万官方接口只给「现存成分」，因此只能靠每日快照累积真值时间线；
  历史回看用 ``in_date`` 单端过滤 + 剔除已退市/ST，标注 ``upper_bound``。

成员版本表 ``board_member_version`` 用差分生成 enter/exit 事件：
中证线今日即可产出真实事件（82 期历史截面），申万线要等第二个快照日才有事件。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

import pandas as pd
from sqlalchemy import delete, select, text

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, read_dimension
from ..db.models import BoardMemberVersion, DelistInfo, StInterval
from ..db.sqlite import session_scope
from .boards import CSI_MEMBER_CALIBER, SW_MEMBER_CALIBER

logger = get_logger(__name__)


# ---------------------------------------------------------------- 成分读取
def csi_weight_frames() -> pd.DataFrame:
    """中证权重明细：trade_date / index_code / con_code / weight。"""
    df = read_dataset("csi_industry_weight", "normalized", date_col="trade_date")
    if df.empty:
        return df
    out = df[["trade_date", "index_code", "con_code", "weight"]].copy()
    out["board_id"] = "csi:" + out["index_code"].astype(str)
    out["weight"] = pd.to_numeric(out["weight"], errors="coerce")
    return out


def csi_member_dates() -> list[str]:
    df = read_dataset("csi_industry_weight", "normalized", date_col="trade_date")
    if df.empty:
        return []
    return sorted(df["trade_date"].astype(str).unique())


def csi_members_asof(df: pd.DataFrame, as_of: str) -> pd.DataFrame:
    """取 as_of 当日生效的中证成分（用最近一期 ≤ as_of 的权重截面）。"""
    if df.empty:
        return df
    dates = df.loc[df["trade_date"] <= as_of, "trade_date"]
    if dates.empty:
        return df.iloc[0:0]
    latest = dates.max()
    return df[df["trade_date"] == latest].copy()


def sw_members_asof(as_of: str, *, drop_st: bool = True, drop_delisted: bool = True) -> pd.DataFrame:
    """申万历史成分近似：in_date ≤ as_of，可选剔除已退市与当日 ST。

    返回列：board_id / ts_code / l1_code。
    """
    member = read_dimension("sw_member_raw")
    if member.empty:
        return pd.DataFrame(columns=["board_id", "ts_code", "l1_code"])

    df = member[["ts_code", "l1_code", "in_date", "out_date", "name"]].copy()
    df["in_date"] = df["in_date"].astype(str).str.replace("-", "").str.slice(0, 8)
    iso = as_of.replace("-", "")
    df = df[(df["in_date"] != "") & (df["in_date"] <= iso)]
    df["board_id"] = "sw:" + df["l1_code"].astype(str)

    if drop_delisted:
        with session_scope() as session:
            delist = {str(c): str(d) for c, d in session.execute(select(DelistInfo.ts_code, DelistInfo.delist_date)).all()}
        df = df[~df["ts_code"].map(lambda c: str(delist.get(c, "unknown")) not in ("unknown", "") and str(delist.get(c)) < as_of)]

    if drop_st:
        with session_scope() as session:
            rows = session.execute(select(StInterval.ts_code, StInterval.start_date, StInterval.end_date, StInterval.is_st)).all()
        st_map: dict[str, list[tuple[str, str]]] = {}
        for ts_code, start, end, is_st in rows:
            if is_st:
                st_map.setdefault(str(ts_code), []).append((str(start), str(end)))
        if st_map:
            def _is_st(code: str) -> bool:
                for start, end in st_map.get(code, []):
                    if start <= as_of and (end == "unknown" or end > as_of):
                        return True
                return False

            df = df[~df["ts_code"].map(_is_st)]

    return df[["board_id", "ts_code", "l1_code"]].drop_duplicates()


# ------------------------------------------------------------ 成员版本表
def build_member_version(db_path=None) -> dict[str, object]:
    """差分生成 enter / exit 事件，写入 ``board_member_version``。

    * 中证线：逐期权重截面两两差分（真实历史事件，立即可用）；
    * 申万线：每日快照两两差分（当前仅 1 个快照日，无事件；逻辑由单测覆盖）。
    """
    events: list[dict[str, object]] = []

    # ---- 中证：按 board 逐期差分 ----
    weights = csi_weight_frames()
    csi_events = 0
    if not weights.empty:
        for board_id, group in weights.groupby("board_id"):
            dates = sorted(group["trade_date"].unique())
            prev: set[str] | None = None
            for day in dates:
                current = set(group.loc[group["trade_date"] == day, "con_code"].astype(str))
                if prev is None:
                    prev = current
                    continue
                for code in current - prev:
                    events.append(
                        {
                            "board_id": board_id,
                            "caliber": CSI_MEMBER_CALIBER,
                            "ts_code": code,
                            "event": "enter",
                            "effective_date": day,
                            "snapshot_date": day,
                            "source": "tushare.index_weight",
                            "created_at": now_utc_iso(),
                        }
                    )
                for code in prev - current:
                    events.append(
                        {
                            "board_id": board_id,
                            "caliber": CSI_MEMBER_CALIBER,
                            "ts_code": code,
                            "event": "exit",
                            "effective_date": day,
                            "snapshot_date": day,
                            "source": "tushare.index_weight",
                            "created_at": now_utc_iso(),
                        }
                    )
                csi_events += len(current ^ prev)
                prev = current

    # ---- 申万：快照差分 ----
    sw_events = 0
    snapshot_dates: list[str] = []
    with session_scope(db_path) as session:
        snapshot_dates = [
            str(d) for d in session.execute(text("SELECT DISTINCT as_of_date FROM sw_member_snapshot ORDER BY as_of_date")).scalars().all()
        ]
    if len(snapshot_dates) >= 2:
        prev: dict[str, set[str]] | None = None
        for day in snapshot_dates:
            with session_scope(db_path) as session:
                rows = session.execute(
                    text("SELECT l1_code, ts_code FROM sw_member_snapshot WHERE as_of_date=:d"), {"d": day}
                ).all()
            current: dict[str, set[str]] = {}
            for l1, ts_code in rows:
                current.setdefault(f"sw:{l1}", set()).add(str(ts_code))
            if prev is not None:
                for board_id in set(prev) | set(current):
                    before, after = prev.get(board_id, set()), current.get(board_id, set())
                    for code in after - before:
                        events.append(
                            {
                                "board_id": board_id, "caliber": SW_MEMBER_CALIBER, "ts_code": code,
                                "event": "enter", "effective_date": day, "snapshot_date": day,
                                "source": "sw_member_snapshot", "created_at": now_utc_iso(),
                            }
                        )
                        sw_events += 1
                    for code in before - after:
                        events.append(
                            {
                                "board_id": board_id, "caliber": SW_MEMBER_CALIBER, "ts_code": code,
                                "event": "exit", "effective_date": day, "snapshot_date": day,
                                "source": "sw_member_snapshot", "created_at": now_utc_iso(),
                            }
                        )
                        sw_events += 1
            prev = current

    with session_scope(db_path) as session:
        session.execute(delete(BoardMemberVersion))
        if events:
            session.bulk_insert_mappings(BoardMemberVersion, events)

    return {
        "csi_events": csi_events,
        "sw_events": sw_events,
        "total_events": len(events),
        "snapshot_dates": snapshot_dates,
        "csi_snapshot_dates": len(csi_member_dates()),
        "note": "申万事件需 ≥2 个快照日；当前快照日不足时 only 中证线产出事件",
    }


def member_version_stats(db_path=None) -> dict[str, object]:
    with session_scope(db_path) as session:
        rows = session.execute(
            text(
                "SELECT caliber, event, COUNT(*) FROM board_member_version GROUP BY 1,2 ORDER BY 1,2"
            )
        ).all()
        span = session.execute(
            text("SELECT MIN(effective_date), MAX(effective_date) FROM board_member_version")
        ).fetchone()
    stats: dict[str, dict[str, int]] = {}
    for caliber, event, count in rows:
        stats.setdefault(str(caliber), {})[str(event)] = int(count)
    return {"by_caliber": stats, "first_date": span[0], "last_date": span[1], "total": sum(sum(v.values()) for v in stats.values())}


def iter_membership(trade_dates: list[str], caliber: str) -> Iterator[tuple[str, pd.DataFrame]]:
    """按交易日产出当日成分（date, DataFrame[board_id, ts_code]），供广度计算流式消费。"""
    if caliber == CSI_MEMBER_CALIBER:
        weights = csi_weight_frames()
        for day in trade_dates:
            snap = csi_members_asof(weights, day)
            yield day, snap[["board_id", "ts_code"]].drop_duplicates()
    elif caliber == SW_MEMBER_CALIBER:
        member = read_dimension("sw_member_raw")
        if member.empty:
            for day in trade_dates:
                yield day, pd.DataFrame(columns=["board_id", "ts_code"])
            return
        member = member[["ts_code", "l1_code", "in_date"]].copy()
        member["in_date"] = member["in_date"].astype(str).str.replace("-", "").str.slice(0, 8)
        member["board_id"] = "sw:" + member["l1_code"].astype(str)
        for day in trade_dates:
            iso = day.replace("-", "")
            sub = member[member["in_date"] <= iso]
            yield day, sub[["board_id", "ts_code"]].drop_duplicates()
    else:
        raise ValueError(f"unknown caliber: {caliber}")
