"""全站近 5 年历史回放（时间旅行）与后续 T+5 / T+20 真实走势验证引擎。

严格遵守零未来函数原则：
- 当 ``show_future=False``（盲测模式）：所有快照、节奏、宏观水温与详情曲线均严格截断至 ``asof`` 当日；
- 当 ``show_future=True``（验证复盘模式）：在保持 ``asof`` 当日信号不变的前提下，额外计算 ``T+5`` / ``T+20`` 真实涨跌幅，
  并允许详情页走势图向后延伸最多 60 个交易日（前端以虚线/高亮区区分）。
"""

from __future__ import annotations

from typing import Any

from . import views

REPLAY_PRESETS: list[dict[str, str]] = [
    {"date": "2024-02-05", "label": "2024-02-05 极限冰点"},
    {"date": "2024-09-24", "label": "2024-09-24 底部启动"},
    {"date": "2025-04-07", "label": "2025-04-07 恐慌急杀"},
    {"date": "2026-12-03", "label": "2026-12-03 过热见顶"},
    {"date": "2026-12-07", "label": "2026-12-07 近期冰点"},
]


def _all_trade_dates() -> list[str]:
    if not views.table_exists("v_market_regime"):
        return []
    df = views.query("SELECT trade_date FROM v_market_regime ORDER BY trade_date")
    return [str(d) for d in df["trade_date"].tolist() if d]


def available_trade_dates(max_days: int = 1260) -> dict[str, Any]:
    """返回近 5 年可用交易日列表与经典历史复盘节点。"""
    all_dates = _all_trade_dates()
    if not all_dates:
        return {"dates": [], "min_date": None, "max_date": None, "presets": []}
    dates = all_dates[-max_days:] if len(all_dates) > max_days else all_dates
    dset = set(dates)
    presets = [p for p in REPLAY_PRESETS if p["date"] in dset]
    return {
        "dates": dates,
        "min_date": dates[0],
        "max_date": dates[-1],
        "presets": presets,
    }


def resolve_asof(asof: str | None) -> tuple[str | None, str | None, bool]:
    """将输入日期对齐到最近 <= asof 的交易日，返回 (effective_date, latest_date, is_replay)。"""
    all_dates = _all_trade_dates()
    if not all_dates:
        return None, None, False
    latest = all_dates[-1]
    if not asof or not str(asof).strip():
        return latest, latest, False
    target = str(asof).strip()[:10]
    if target >= latest:
        return latest, latest, False
    # 二分/顺序找最近 <= target 的交易日
    cand = [d for d in all_dates if d <= target]
    if not cand:
        return all_dates[0], latest, True
    eff = cand[-1]
    return eff, latest, eff < latest


def offset_trade_date(base_date: str, offset_days: int) -> str | None:
    """从交易日历中取 base_date 之后第 offset_days 个交易日（若超出最新日则返回最新日或 None）。"""
    all_dates = _all_trade_dates()
    if not all_dates or base_date not in all_dates:
        return None
    idx = all_dates.index(base_date)
    nxt = idx + offset_days
    if nxt < 0:
        return all_dates[0]
    if nxt >= len(all_dates):
        return None
    return all_dates[nxt]


def future_end_date(base_date: str, forward_days: int = 60) -> str:
    """详情页显示未来走势时的截止日期（最多向后延伸 forward_days 个交易日）。"""
    all_dates = _all_trade_dates()
    if not all_dates or base_date not in all_dates:
        return base_date
    idx = all_dates.index(base_date)
    return all_dates[min(len(all_dates) - 1, idx + forward_days)]


def attach_board_future_returns(items: list[dict[str, Any]], asof: str) -> None:
    """为历史板块列表批量附加 T+5 / T+20 真实后续涨跌幅。"""
    if not items or not views.table_exists("v_board_trend"):
        return
    t5 = offset_trade_date(asof, 5)
    t20 = offset_trade_date(asof, 20)
    dates = [d for d in (asof, t5, t20) if d]
    bids = sorted({str(r.get("board_id") or "") for r in items if r.get("board_id")})
    if not bids or len(dates) < 2:
        return
    bph = ",".join("?" for _ in bids)
    dph = ",".join("?" for _ in dates)
    df = views.query(
        f"SELECT board_id, trade_date, close FROM v_board_trend "
        f"WHERE board_id IN ({bph}) AND trade_date IN ({dph})",
        [*bids, *dates],
    )
    px: dict[tuple[str, str], float] = {
        (str(r["board_id"]), str(r["trade_date"])): float(r["close"])
        for r in views.records(df)
        if r.get("close") is not None and float(r["close"]) > 0
    }
    for r in items:
        bid = str(r.get("board_id") or "")
        c0 = px.get((bid, asof))
        if not c0:
            continue
        c5 = px.get((bid, t5)) if t5 else None
        c20 = px.get((bid, t20)) if t20 else None
        r["fwd5_ret"] = round(c5 / c0 - 1.0, 4) if c5 else None
        r["fwd20_ret"] = round(c20 / c0 - 1.0, 4) if c20 else None


def attach_chain_future_returns(items: list[dict[str, Any]], asof: str) -> None:
    """为历史产业链/细分环节列表批量附加 T+5 / T+20 真实后续涨跌幅。"""
    if not items or not views.table_exists("v_chain_trend"):
        return
    t5 = offset_trade_date(asof, 5)
    t20 = offset_trade_date(asof, 20)
    dates = [d for d in (asof, t5, t20) if d]
    if len(dates) < 2:
        return
    dph = ",".join("?" for _ in dates)
    df = views.query(
        f"SELECT chain_id, node_id, trade_date, close FROM v_chain_trend "
        f"WHERE trade_date IN ({dph})",
        dates,
    )
    px: dict[tuple[str, str, str], float] = {
        (str(r["chain_id"]), str(r["node_id"]), str(r["trade_date"])): float(r["close"])
        for r in views.records(df)
        if r.get("close") is not None and float(r["close"]) > 0
    }
    for r in items:
        cid = str(r.get("chain_id") or "")
        nid = str(r.get("node_id") or "")
        c0 = px.get((cid, nid, asof))
        if not c0:
            continue
        c5 = px.get((cid, nid, t5)) if t5 else None
        c20 = px.get((cid, nid, t20)) if t20 else None
        r["fwd5_ret"] = round(c5 / c0 - 1.0, 4) if c5 else None
        r["fwd20_ret"] = round(c20 / c0 - 1.0, 4) if c20 else None


def attach_stock_future_returns(items: list[dict[str, Any]], asof: str) -> None:
    """为历史个股列表批量附加 T+5 / T+20 真实后续涨跌幅。"""
    if not items or not views.table_exists("v_company_trend"):
        return
    t5 = offset_trade_date(asof, 5)
    t20 = offset_trade_date(asof, 20)
    dates = [d for d in (asof, t5, t20) if d]
    codes = sorted({str(r.get("ts_code") or "") for r in items if r.get("ts_code")})
    if not codes or len(dates) < 2:
        return
    cph = ",".join("?" for _ in codes)
    dph = ",".join("?" for _ in dates)
    df = views.query(
        f"SELECT ts_code, trade_date, close_fwd FROM v_company_trend "
        f"WHERE ts_code IN ({cph}) AND trade_date IN ({dph})",
        [*codes, *dates],
    )
    px: dict[tuple[str, str], float] = {
        (str(r["ts_code"]), str(r["trade_date"])): float(r["close_fwd"])
        for r in views.records(df)
        if r.get("close_fwd") is not None and float(r["close_fwd"]) > 0
    }
    for r in items:
        code = str(r.get("ts_code") or "")
        c0 = px.get((code, asof))
        if not c0:
            continue
        c5 = px.get((code, t5)) if t5 else None
        c20 = px.get((code, t20)) if t20 else None
        r["fwd5_ret"] = round(c5 / c0 - 1.0, 4) if c5 else None
        r["fwd20_ret"] = round(c20 / c0 - 1.0, 4) if c20 else None


def build_replay_cockpit_rows(asof: str, base_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """基于历史实证表 + 趋势/广度表，在毫秒级还原任意历史交易日 asof 的驾驶舱板块截面。"""
    from ..research.empirical import RHYTHM_META

    if not base_rows or not views.table_exists("v_empirical_board_hist"):
        return []
    bids = [str(r["board_id"]) for r in base_rows if r.get("board_id")]
    bph = ",".join("?" for _ in bids)

    emp_df = views.query(
        f"SELECT board_id, valuation_odds, fundamental_accel, trend_structure, flow_resonance, "
        f"composite_score, quintile, risk_gate, risk_flag_count, rhythm_code "
        f"FROM v_empirical_board_hist WHERE trade_date = ? AND board_id IN ({bph})",
        [asof, *bids],
    )
    emp_map = {str(r["board_id"]): r for r in views.records(emp_df)}

    trend_map: dict[str, dict[str, Any]] = {}
    if views.table_exists("v_board_trend"):
        tdf = views.query(
            f"SELECT board_id, close, ma20, ma60, ret20, ret60, drawdown60 "
            f"FROM v_board_trend WHERE trade_date = ? AND board_id IN ({bph})",
            [asof, *bids],
        )
        trend_map = {str(r["board_id"]): r for r in views.records(tdf)}

    br_map: dict[str, dict[str, Any]] = {}
    if views.table_exists("v_board_breadth"):
        bdf = views.query(
            f"SELECT board_id, up_ratio, above_ma20_ratio FROM v_board_breadth "
            f"WHERE trade_date = ? AND board_id IN ({bph})",
            [asof, *bids],
        )
        br_map = {str(r["board_id"]): r for r in views.records(bdf)}

    out: list[dict[str, Any]] = []
    for base in base_rows:
        bid = str(base.get("board_id") or "")
        er = emp_map.get(bid)
        if not er:
            continue
        tr = trend_map.get(bid) or {}
        br = br_map.get(bid) or {}
        rc = str(er.get("rhythm_code") or "NEUTRAL")
        rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])
        gate = str(er.get("risk_gate") or "CAUTION")
        score = float(er.get("composite_score") or 50.0)
        val_odds = float(er.get("valuation_odds") or 50.0)
        rf_cnt = int(er.get("risk_flag_count") or 0)
        ma20_r = br.get("above_ma20_ratio")
        ret20 = tr.get("ret20")

        # 映射历史当日 5 大状态区（严格基于当日实证指标，无未来函数）
        if rc == "SHORT_OVERHEAT" or gate == "VETO":
            zone_label = "风险预警区"
            opp = round(score, 0)
            risk = 75.0 if gate == "VETO" else 60.0
        elif rc in ("GOLDEN_CAPITULATION", "CAPITULATION", "LEFT_TRIAL") or val_odds >= 72.0:
            zone_label = "左侧击球区"
            opp = round(max(60.0, score), 0)
            risk = float(min(50, rf_cnt * 25))
        elif rc == "RIGHT_SWEET" and score >= 55.0 and gate == "PASS":
            zone_label = "右侧机会区"
            opp = round(max(65.0, score), 0)
            risk = 0.0
        elif rc == "RIGHT_SWEET":
            zone_label = "趋势持有区"
            opp = round(score, 0)
            risk = float(min(50, rf_cnt * 25))
        elif rc == "NEUTRAL":
            zone_label = "临界观察区"
            opp = round(score, 0)
            risk = float(min(50, rf_cnt * 25))
        else:
            zone_label = "常态观望"
            opp = round(score, 0)
            risk = float(min(50, rf_cnt * 25))

        met_parts = [f"综合分位 {score:.1f}（Q{er.get('quintile')}）", f"估值赔率 {val_odds:.0f}"]
        if ma20_r is not None:
            met_parts.append(f"MA20广度 {float(ma20_r)*100:.0f}%")
        if ret20 is not None:
            met_parts.append(f"20日 {float(ret20)*100:+.1f}%")

        out.append({
            **base,
            "trade_date": asof,
            "zone_label": zone_label,
            "opportunity_readiness": opp,
            "risk_level": risk,
            "close": tr.get("close"),
            "ret20": ret20,
            "above_ma20_ratio": ma20_r,
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "empirical_quintile": er.get("quintile"),
            "empirical_score": er.get("composite_score"),
            "met_conditions": "；".join(met_parts),
            "missing_conditions": f"历史回放截面（{asof}）· 闸门 {gate}",
            "wait_for_trigger": rm["hint"],
        })
    return out
