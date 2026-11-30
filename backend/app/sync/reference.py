"""P1 参考数据加工：ST 区间、退市日期、申万成分快照与历史成员近似还原。

这些逻辑之所以不放在同步引擎里：它们是**派生结论**（reconstruction），需要整表
重算而不是按日增量；放进独立模块便于复算与单测。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Iterable

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, read_dimension
from ..db.models import DelistInfo, InstrumentMaster, StInterval, SwMemberSnapshot, SwMembershipRecon
from ..db.sqlite import session_scope

logger = get_logger(__name__)

ST_PREFIXES = ("*ST", "ST", "S*ST", "SST", "S")
_DERIVED_PREFIXES = ("XD", "XR", "DR", "N", "C", "U", "W", "G")


def strip_market_prefix(name: str) -> str:
    """去掉除权除息/新股等临时前缀，避免把「XD*ST」判成非 ST。"""
    text = str(name or "").strip().upper()
    changed = True
    while changed and text:
        changed = False
        for prefix in _DERIVED_PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix):]
                changed = True
    return text


def is_st_name(name: str) -> bool:
    text = strip_market_prefix(name)
    return text.startswith(("*ST", "ST", "S*ST", "SST"))


def _iso(value: Any) -> str:
    if value is None:
        return "unknown"
    text = str(value).strip()
    if not text or text.lower() in ("nan", "none", "nat"):
        return "unknown"
    digits = text.replace("-", "")[:8]
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return text


# ---------------------------------------------------------------- ST 区间重建
def build_st_interval_rows(changes: pd.DataFrame) -> list[dict[str, Any]]:
    """纯函数：从完整的 ``stock_namechange`` 表重建 ``[start_date, end_date)`` 状态区间。

    必须在过滤 ``is_st`` **之前**先按股票全量更名序列补全 ``end_date``，
    否则摘帽更名行会被过滤掉，导致曾经 ST 且缺 ``end_date`` 的股票被误判为永久 ST。
    """
    if changes.empty:
        return []
    df = changes.copy()
    df["start_date"] = df["start_date"].map(_iso)
    df["end_date"] = df["end_date"].map(_iso) if "end_date" in df.columns else "unknown"
    df["ann_date"] = df["ann_date"].map(_iso) if "ann_date" in df.columns else "unknown"
    df["is_st"] = df["name"].map(is_st_name)
    df = df[df["start_date"] != "unknown"].sort_values(["ts_code", "start_date"])

    rows: list[dict[str, Any]] = []
    fetched_at = now_utc_iso()
    for ts_code, group in df.groupby("ts_code"):
        group = group.reset_index(drop=True)
        for idx, row in group.iterrows():
            start = row["start_date"]
            end = row["end_date"]
            if end == "unknown" and idx + 1 < len(group):
                end = group.loc[idx + 1, "start_date"]
            rows.append(
                {
                    "ts_code": str(ts_code),
                    "instrument_id": row.get("instrument_id", "unknown"),
                    "name": row["name"],
                    "is_st": bool(row["is_st"]),
                    "start_date": start,
                    "end_date": end,
                    "ann_date": row.get("ann_date", "unknown"),
                    "source": "tushare.namechange",
                    "fetched_at": fetched_at,
                }
            )
    return _merge_adjacent(rows)


def rebuild_st_intervals(db_path=None) -> dict[str, Any]:
    """用 namechange 重建每只股票的 ST 状态区间。

    输出的是「区间」而非「日快照」：``[start_date, end_date)``，``end_date=unknown``
    表示至今有效。相邻同状态区间会合并，避免一份公告切出多段。
    """
    changes = read_dataset("stock_namechange", "normalized", date_col="start_date")
    if changes.empty:
        return {"status": "no_data", "intervals": 0, "stocks": 0, "st_stocks": 0}

    merged = build_st_interval_rows(changes)
    valid_starts = changes["start_date"].map(_iso)
    valid_df = changes[valid_starts != "unknown"]

    with session_scope(db_path) as session:
        session.execute(delete(StInterval))
        session.bulk_insert_mappings(StInterval, merged)

    st_rows = [r for r in merged if r["is_st"]]
    st_stocks = sorted({r["ts_code"] for r in st_rows})
    return {
        "status": "ok",
        "intervals": len(merged),
        "stocks": len(valid_df["ts_code"].unique()),
        "st_intervals": len(st_rows),
        "st_stocks": len(st_stocks),
        "st_stock_sample": st_stocks[:10],
        "first_st_start": min((r["start_date"] for r in st_rows), default="unknown"),
        "last_st_start": max((r["start_date"] for r in st_rows), default="unknown"),
        "namechange_rows": int(len(valid_df)),
    }


def _merge_adjacent(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: (r["ts_code"], r["start_date"])):
        if merged and merged[-1]["ts_code"] == row["ts_code"] and merged[-1]["is_st"] == row["is_st"]:
            last = merged[-1]
            # 区间首尾相接且状态相同 -> 合并
            if last["end_date"] == row["start_date"] or last["end_date"] == "unknown":
                last["end_date"] = row["end_date"]
                last["name"] = row["name"]
                continue
        merged.append(dict(row))
    return merged


def st_state_on(frame: pd.DataFrame, ts_code: str, on_date: str) -> bool:
    """给定区间表与日期，判断该股当日是否处于 ST。"""
    sub = frame[(frame["ts_code"] == ts_code) & frame["is_st"]]
    for _, row in sub.iterrows():
        end = row["end_date"]
        if row["start_date"] <= on_date and (end == "unknown" or end > on_date):
            return True
    return False


# ---------------------------------------------------------------- 退市日期
def rebuild_delist_info(db_path=None) -> dict[str, Any]:
    """stock_basic 无 delist_date 时，用 daily 最后交易日近似退市日。

    近似规则（必须在报告里标注）：退市股的最后交易日通常早于退市日数个交易日
    （退市整理期结束后摘牌），因此该日期是**下界**。
    """
    basic = read_dimension("stock_basic")
    if basic.empty:
        return {"status": "no_data"}

    if "list_status" not in basic.columns:
        return {"status": "no_list_status"}

    delisted = basic[basic["list_status"].astype(str) == "D"].copy()
    if delisted.empty:
        return {"status": "ok", "delisted": 0}

    daily = read_dataset("stock_daily", "normalized", date_col="trade_date")
    last_trade: dict[str, str] = {}
    if not daily.empty:
        last = daily.groupby("ts_code")["trade_date"].max()
        last_trade = {str(k): _iso(v) for k, v in last.items()}

    rows: list[dict[str, Any]] = []
    known = 0
    for _, row in delisted.iterrows():
        ts_code = str(row["ts_code"])
        last_date = last_trade.get(ts_code, "unknown")
        if last_date != "unknown":
            known += 1
        rows.append(
            {
                "ts_code": ts_code,
                "instrument_id": row.get("instrument_id", "unknown"),
                "name": row.get("name", ""),
                "list_date": _iso(row.get("list_date")),
                "delist_date": last_date,
                "method": "last_daily_trade_date" if last_date != "unknown" else "no_data_in_window",
                "source": "tushare.daily",
                "fetched_at": now_utc_iso(),
            }
        )

    with session_scope(db_path) as session:
        session.execute(delete(DelistInfo))
        session.bulk_insert_mappings(DelistInfo, rows)
        # 同步回写 instrument_master.valid_to（仅当原本未知时）
        for row in rows:
            if row["delist_date"] == "unknown":
                continue
            inst = session.get(InstrumentMaster, row["instrument_id"])
            if inst is not None and inst.valid_to in ("unknown", "", None):
                inst.valid_to = row["delist_date"]
                inst.updated_at = now_utc_iso()

    return {
        "status": "ok",
        "delisted": len(delisted),
        "resolved": known,
        "unresolved": len(delisted) - known,
        "resolution_rate": round(known / len(delisted), 4),
        "rule": "取该股 daily 最后交易日作为 valid_to（下界近似）",
        "sample": [r for r in rows[:5]],
    }


# ------------------------------------------------------------ 申万成分快照
def snapshot_sw_members(as_of_date: str | None = None, db_path=None) -> dict[str, Any]:
    """把当前申万成分落一份日快照——从 P1 首个运行日开始，每日一份、只增不改。"""
    member = read_dimension("sw_member_raw")
    if member.empty:
        return {"status": "no_data", "rows": 0}
    as_of = as_of_date or date.today().isoformat()

    records = []
    for _, row in member.iterrows():
        records.append(
            {
                "as_of_date": as_of,
                "ts_code": str(row["ts_code"]),
                "instrument_id": row.get("instrument_id", "unknown"),
                "name": row.get("name", ""),
                "l1_code": row.get("l1_code", ""),
                "l1_name": row.get("l1_name", ""),
                "l2_code": row.get("l2_code", ""),
                "l2_name": row.get("l2_name", ""),
                "l3_code": row.get("l3_code", ""),
                "l3_name": row.get("l3_name", ""),
                "in_date": _iso(row.get("in_date")),
                "out_date": _iso(row.get("out_date")),
                "is_new": str(row.get("is_new", "unknown")),
                "source": "tushare.index_member_all",
                "fetched_at": now_utc_iso(),
            }
        )

    with session_scope(db_path) as session:
        session.execute(delete(SwMemberSnapshot).where(SwMemberSnapshot.as_of_date == as_of))
        session.bulk_insert_mappings(SwMemberSnapshot, records)
        dates = session.execute(select(SwMemberSnapshot.as_of_date).distinct()).scalars().all()

    return {
        "status": "ok",
        "as_of_date": as_of,
        "rows": len(records),
        "snapshot_dates": sorted({str(d) for d in dates}),
        "note": "每日运行 sync_history.py 时会自动追加当日快照（同日重跑覆盖）",
    }


# ------------------------------------------------ 历史成分近似还原（方案②）
def reconstruct_sw_membership(dates: Iterable[str], db_path=None) -> dict[str, Any]:
    """按 ``in_date`` 单端过滤 + 剔除退市股，还原历史成分（标注为上界近似）。"""
    member = read_dimension("sw_member_raw")
    if member.empty:
        return {"status": "no_data"}

    df = member.copy()
    df["in_date"] = df["in_date"].map(_iso)
    df["out_date"] = df["out_date"].map(_iso)

    with session_scope(db_path) as session:
        delist_rows = session.execute(select(DelistInfo.ts_code, DelistInfo.delist_date)).all()
    delist_map = {str(code): _iso(d) for code, d in delist_rows}

    summary: list[dict[str, Any]] = []
    insert_rows: list[dict[str, Any]] = []
    for snap in dates:
        iso = _iso(snap)
        alive = df[(df["in_date"] != "unknown") & (df["in_date"] <= iso)]
        # 剔除「在该截面之前已退市」的股票：退市日 < 截面日 则不在市
        keep = []
        for _, row in alive.iterrows():
            delist_date = delist_map.get(str(row["ts_code"]), "unknown")
            if delist_date != "unknown" and delist_date < iso:
                continue
            keep.append(row)
        if not keep:
            summary.append({"date": iso, "members": 0, "l1_count": 0})
            continue
        sub = pd.DataFrame(keep)
        for _, row in sub.iterrows():
            insert_rows.append(
                {
                    "as_of_date": iso,
                    "ts_code": str(row["ts_code"]),
                    "instrument_id": row.get("instrument_id", "unknown"),
                    "l1_code": str(row.get("l1_code", "")),
                    "l3_code": str(row.get("l3_code", "")),
                    "method": "in_date_delist_filter",
                    "note": "upper_bound",
                }
            )
        summary.append(
            {
                "date": iso,
                "members": int(sub["ts_code"].nunique()),
                "l1_count": int(sub["l1_code"].nunique()),
                "excluded_delisted": int(len(alive) - len(sub)),
            }
        )

    with session_scope(db_path) as session:
        session.execute(delete(SwMembershipRecon))
        if insert_rows:
            session.bulk_insert_mappings(SwMembershipRecon, insert_rows)

    return {
        "status": "ok",
        "method": "in_date_delist_filter",
        "bias": "upper_bound",
        "bias_note": "index_member_all 不含 out_date（退出成分），只能按 in_date 过滤并剔除已退市股，"
                     "因此历史截面会多算「被调出行业但未退市」的股票，属上界近似。",
        "snapshots": summary,
        "rows": len(insert_rows),
    }


# ------------------------------------------------ 中证行业权重（方案①）统计
def csi_weight_summary(start: str = "2020-01-01") -> dict[str, Any]:
    weights = read_dataset("csi_industry_weight", "normalized", date_col="trade_date")
    if weights.empty:
        return {"available": False, "reason": "未落盘 csi_industry_weight"}
    df = weights[weights["trade_date"] >= start].copy()
    if df.empty:
        return {"available": False, "reason": f"{start} 之后无数据"}
    df["weight"] = pd.to_numeric(df["weight"], errors="coerce")
    per_date = df.groupby(["trade_date", "index_code"]).agg(
        constituents=("con_code", "nunique"), weight_sum=("weight", "sum")
    ).reset_index()
    coverage = per_date.groupby("index_code")["trade_date"].nunique()
    quality = per_date["weight_sum"].between(99.0, 101.0).mean()
    return {
        "available": True,
        "rows": int(len(df)),
        "dates": int(df["trade_date"].nunique()),
        "indices": int(df["index_code"].nunique()),
        "first_date": str(df["trade_date"].min()),
        "last_date": str(df["trade_date"].max()),
        "constituents_min": int(per_date["constituents"].min()),
        "constituents_max": int(per_date["constituents"].max()),
        "weight_sum_in_range_ratio": round(float(quality), 4),
        "date_coverage_by_index": {str(k): int(v) for k, v in coverage.items()},
    }
