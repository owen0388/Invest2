"""驾驶舱独立重算审计。

这里的实现**刻意不复用** ``cockpit.evaluate``：所有条件都从底层表按 DESIGN 的定义
重新写一遍。如果只调一次生产函数来「验证」生产函数，那什么也证明不了。

用途：验收报告第 3 问（抽 3 个不同状态区板块，绕开快照代码重算，差异须为 0）。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..db.lake import read_dataset
from .cockpit import EXPANDING_MIN_PERIODS, OPP_KEYS, RISK_KEYS, THRESHOLDS, ZONE_RISK, ZONE_ORDER, _zone
from .style import style_map


def _avg_rank_pct(hist: list[float], x: float) -> float | None:
    """as-of 扩展分位的独立实现（平均秩口径），不使用 pandas 的 expanding.rank。"""
    if len(hist) < EXPANDING_MIN_PERIODS:
        return None
    n = len(hist)
    lt = sum(1 for v in hist if v < x)
    eq = sum(1 for v in hist if v == x)
    return (lt + (eq + 1) / 2.0) / n


def _leader_ret5(board_id: str, day: str) -> float | None:
    """按 P7 冻结规则现算该板块当日的 leader 标签，再取近 5 日收益中位。

    不复用驾驶舱的快照列——那是被测对象；这里只依赖 P7 的角色定义（冻结代码）
    与原始行情，属于独立路径。
    """
    from ..research.backtest import BtContext
    from ..research.roles import build_role_snapshot

    ctx = BtContext.build(with_etf=False)
    sel = pd.DataFrame([{"rebalance_date": day, "next_date": day, "board_list": [board_id]}])
    roles = build_role_snapshot(sel, calendar=ctx.dates)
    if roles.empty:
        return None
    lead = roles[roles["is_leader"].fillna(False).astype(bool)]
    if lead.empty:
        return None
    codes = set(lead["ts_code"].astype(str))
    start = (pd.Timestamp(day) - pd.Timedelta(days=40)).strftime("%Y-%m-%d")
    px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
    adj = read_dataset("stock_adj_factor", "normalized", start=start, end=day, date_col="trade_date")
    px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close"]].copy()
    px["close"] = pd.to_numeric(px["close"], errors="coerce")
    if not adj.empty:
        adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
        adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")
        px = px.merge(adj, on=["ts_code", "trade_date"], how="left")
    if "adj_factor" not in px.columns:
        px["adj_factor"] = 1.0
    px = px.sort_values(["ts_code", "trade_date"])
    px["adj_factor"] = px.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
    px["px"] = px["close"] * px["adj_factor"]
    rets = []
    for _c, g in px.groupby("ts_code", observed=True):
        tail = g.tail(6)
        if len(tail) == 6 and float(tail["px"].iloc[0]) > 0:
            rets.append(float(tail["px"].iloc[-1]) / float(tail["px"].iloc[0]) - 1.0)
    return float(np.median(rets)) if rets else None


def recompute_board(day: str, board_id: str) -> dict[str, Any]:
    t = THRESHOLDS
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    s = trend[trend["board_id"] == board_id].sort_values("trade_date").reset_index(drop=True)
    if s.empty:
        return {"status": "missing_board"}
    for c in ("close", "ma20", "ma60", "ret20"):
        s[c] = pd.to_numeric(s[c], errors="coerce")
    pos = s.index[s["trade_date"].astype(str) == day]
    if len(pos) == 0:
        return {"status": "missing_day"}
    i = int(pos[0])

    close, ma20 = float(s.loc[i, "close"]), float(s.loc[i, "ma20"])
    ma20_5 = float(s.loc[i - 5, "ma20"]) if i >= 5 else np.nan
    ret20 = s.loc[i, "ret20"]
    ma60_dev = close / float(s.loc[i, "ma60"]) - 1.0 if pd.notna(s.loc[i, "ma60"]) else None

    hist_ret = [float(v) for v in s.loc[:i, "ret20"] if pd.notna(v)]
    ret20_pct = _avg_rank_pct(hist_ret, float(ret20)) if pd.notna(ret20) else None
    devs = [float(c) / float(m) - 1.0 for c, m in zip(s.loc[:i, "close"], s.loc[:i, "ma60"])
            if pd.notna(c) and pd.notna(m) and float(m) > 0]
    dev_pct = _avg_rank_pct(devs, ma60_dev) if ma60_dev is not None else None
    near_high = bool(close >= float(s.loc[max(0, i - 19):i, "close"].max()) * (1 - t["near_high_gap"]))

    b = read_dataset("board_breadth", "research", date_col="trade_date")
    bs = b[b["board_id"] == board_id].sort_values("trade_date").reset_index(drop=True)
    bs["r"] = pd.to_numeric(bs["above_ma20_ratio"], errors="coerce")
    j = int(bs.index[bs["trade_date"].astype(str) == day][0])
    above = float(bs.loc[j, "r"]) if pd.notna(bs.loc[j, "r"]) else None
    prev10 = bs.loc[j - 10, "r"] if j >= 10 else np.nan
    chg10 = (above - float(prev10)) if (above is not None and pd.notna(prev10)) else None
    peak20 = float(bs.loc[max(0, j - 19):j, "r"].max())
    dd20 = (peak20 - above) if above is not None else None

    d = read_dataset("board_dimension", "research", start=day, end=day, date_col="trade_date")
    row = d[d["board_id"] == board_id]
    q = {c: (float(row[c].iloc[0]) if len(row) and pd.notna(row[c].iloc[0]) else None)
         for c in ("q_pb", "q_ep", "q_dv", "q_amt_share", "q_mf", "q_margin")}

    leader_ret5 = _leader_ret5(board_id, day)
    style = style_map().get(board_id)

    if style == "cyclical":
        cond_val = q["q_pb"] is not None and q["q_pb"] <= t["pb_low_cyclical"]
    elif style == "dividend":
        cond_val = (q["q_pb"] is not None and q["q_pb"] <= t["pb_low_dividend"]
                    and q["q_dv"] is not None and q["q_dv"] >= t["dv_high_dividend"])
    elif style == "growth":
        cond_val = ((q["q_ep"] is not None and q["q_ep"] >= t["ep_high_growth"])
                    or (q["q_pb"] is not None and q["q_pb"] <= t["pb_low_growth"]))
    else:
        cond_val = False

    cond_crowd = q["q_amt_share"] is not None and q["q_amt_share"] <= t["amt_share_low"]
    cond_trend = bool(close > ma20 and pd.notna(ma20_5) and ma20 > ma20_5)
    cond_breadth = (above is not None and above >= t["breadth_up"]) or (
        above is not None and chg10 is not None and chg10 >= t["breadth_gain10"])
    flag_leader = (leader_ret5 is not None and leader_ret5 < t["leader_drop5"]) or (
        q["q_margin"] is not None and q["q_margin"] >= t["margin_high"]
        and q["q_mf"] is not None and q["q_mf"] <= t["mf_low"])
    cond_flow = (q["q_mf"] is not None and q["q_mf"] >= t["mf_ok"]) and not flag_leader

    flags = {
        "flag_crowd_high": bool(q["q_amt_share"] is not None and q["q_amt_share"] >= t["crowd_high"]),
        "flag_accel_high": bool((ret20_pct is not None and ret20_pct >= t["accel_pct"])
                                or (dev_pct is not None and dev_pct >= t["accel_pct"])),
        "flag_breadth_div": bool(near_high and dd20 is not None and dd20 >= t["breadth_div_drop"]),
        "flag_leader_drop": bool(flag_leader),
    }
    opps = {
        "cond_val_low": bool(cond_val), "cond_crowd_low": bool(cond_crowd),
        "cond_trend_turn": bool(cond_trend), "cond_breadth_up": bool(cond_breadth),
        "cond_flow_ok": bool(cond_flow),
    }
    readiness = round(sum(opps.values()) / len(opps) * 100, 2)
    risk = round(sum(flags.values()) / len(flags) * 100, 2)
    return {
        "status": "ok", "board_id": board_id, "style": style,
        "opps": opps, "flags": flags,
        "opportunity_readiness": readiness, "risk_level": risk,
        "leader_ret5": leader_ret5,
        "metrics": {"q_pb": q["q_pb"], "q_ep": q["q_ep"], "q_dv": q["q_dv"],
                    "q_amt_share": q["q_amt_share"], "q_mf": q["q_mf"],
                    "above_ma20_ratio": above, "above_ma20_chg10": chg10,
                    "ret20_pct": ret20_pct, "ma60_dev_pct": dev_pct},
    }


def audit_sample(day: str, snapshot: pd.DataFrame, *, per_zone: int = 1) -> list[dict[str, Any]]:
    """从不同状态区各抽 1 个板块，逐项比对重算与落库。"""
    rows: list[dict[str, Any]] = []
    picked: list[pd.Series] = []
    for zone in (ZONE_ORDER[1], ZONE_ORDER[2], ZONE_ORDER[0], ZONE_ORDER[3], ZONE_ORDER[4]):
        sub = snapshot[snapshot["zone_label"] == zone]
        if sub.empty:
            continue
        picked.append(sub.iloc[len(picked) % len(sub)])
        if len(picked) >= 3:
            break

    for row in picked:
        got = recompute_board(day, str(row["board_id"]))
        if got["status"] != "ok":
            rows.append({"board_id": row["board_id"], "status": got["status"], "match": False})
            continue
        stored_opps = {k: bool(row[k]) for k in OPP_KEYS}
        stored_flags = {k: bool(row[k]) for k in RISK_KEYS}
        expect_zone = _zone(got["opps"], got["risk_level"], got["opportunity_readiness"],
                            bool(row["in_pool"]))
        rows.append({
            "status": "ok",
            "board_id": row["board_id"],
            "board_name": row["board_name"],
            "zone_label": row["zone_label"],
            "recomputed_zone": expect_zone,
            "opps_match": got["opps"] == stored_opps,
            "flags_match": got["flags"] == stored_flags,
            "readiness_diff": round(abs(got["opportunity_readiness"] - float(row["opportunity_readiness"])), 6),
            "risk_diff": round(abs(got["risk_level"] - float(row["risk_level"])), 6),
            "leader_ret5": got["leader_ret5"],
            "metrics": got["metrics"],
            "match": (got["opps"] == stored_opps and got["flags"] == stored_flags
                      and expect_zone == row["zone_label"]
                      and abs(got["opportunity_readiness"] - float(row["opportunity_readiness"])) < 1e-6
                      and abs(got["risk_level"] - float(row["risk_level"])) < 1e-6),
        })
    return rows
