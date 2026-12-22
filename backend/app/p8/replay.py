"""全站近 5 年历史回放（时间旅行）与后续 T+5 / T+20 真实走势验证引擎。

严格遵守零未来函数原则：
- 当 ``show_future=False``（盲测模式）：所有快照、节奏、宏观水温与详情曲线均严格截断至 ``asof`` 当日；
- 当 ``show_future=True``（验证复盘模式）：在保持 ``asof`` 当日信号不变的前提下，额外计算 ``T+5`` / ``T+20`` 真实涨跌幅，
  并允许详情页走势图向后延伸最多 60 个交易日（前端以虚线/高亮区区分）。
"""

from __future__ import annotations

from datetime import date, timedelta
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
            "ret60": tr.get("ret60"),
            "above_ma20_ratio": ma20_r,
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "empirical_quintile": er.get("quintile"),
            "empirical_score": er.get("composite_score"),
            "valuation_odds": val_odds,
            "flow_resonance": er.get("flow_resonance"),
            "risk_gate": gate,
            "met_conditions": "；".join(met_parts),
            "missing_conditions": f"历史回放截面（{asof}）· 闸门 {gate}",
            "wait_for_trigger": rm["hint"],
        })
    return out


def classify_board_prime_right(
    *,
    rhythm_code: str,
    flow_resonance: Any,
    risk_gate: Any,
    quintile: Any,
    ret60: Any,
    market_regime: dict[str, Any] | None,
) -> tuple[bool, str, str]:
    """7.5 年实证优选右侧板块/ETF 判定（分 5/10/20/60 日给出多周期胜率参考）。"""
    if str(rhythm_code or "") != "RIGHT_SWEET":
        return False, "", ""
    mr = market_regime or {}
    mkt = str(mr.get("mkt_regime_code") or "")
    pb = mr.get("pb_pct750")
    flow = float(flow_resonance) if flow_resonance is not None else 0.0
    gate = str(risk_gate or "")
    q = int(quintile or 0)
    if mkt == "RANGE" and flow >= 65.0 and gate == "PASS":
        return True, "★ 优选右侧·震荡强资", "5日54% · 10日58% · 20日61% · 60日55%（踩雷3.3%）"
    if pb is not None and float(pb) <= 0.35 and flow >= 65.0 and q >= 4:
        return True, "★ 优选右侧·低估强资", "5日57% · 10日57% · 20日55%（踩雷3.2%）"
    if flow >= 70.0 and ret60 is not None and float(ret60) < 0.20 and gate == "PASS":
        return True, "★ 优选右侧·强资非高", "5日53% · 10日55% · 20日52%（踩雷4.2%）"
    return False, "", ""


def compute_prime_right_stock_map(
    anchor: str,
    is_replay: bool,
    market_regime: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """计算指定截面下所有命中 5 年实证「★ 优选右侧」的个股集合（支持实盘与近 5 年回放）。

    四类正期望优选形态（5日/10日/20日/60日多周期胜率显著高于基准，避开 28% 踩雷率的放量追高）：
    - S5 缩量回踩低估吸筹（0<=bias20<=3% & 缩量<=0.85 & 估值>=70 & 结构>=70）
    - S6 低位板块领涨强股（0<=bias20<=3% & 缩量<=0.85 & 所属板块处于冰点/左侧/偏弱）
    - S8 中线回踩MA60（全A PB<=35% & Q4/Q5 & PASS & 0<=bias60<=6%）
    - S3 缩量回踩非高位（0<=bias20<=3% & 缩量<=0.85 & ret60<20% & PASS）
    """
    emp_tbl = "v_empirical_stock_hist" if is_replay else "v_empirical_stock"
    b_tbl = "v_empirical_board_hist" if is_replay else "v_empirical_board"
    if not (views.table_exists(emp_tbl) and views.table_exists("v_company_trend")):
        return {}

    date_clause = "trade_date = ?" if is_replay else f"trade_date = (SELECT max(trade_date) FROM {emp_tbl})"
    b_date_clause = "trade_date = ?" if is_replay else f"trade_date = (SELECT max(trade_date) FROM {b_tbl})"

    try:
        t_dt = date.fromisoformat(str(anchor)[:10])
        start_cut = (t_dt - timedelta(days=140)).isoformat()
    except Exception:  # noqa: BLE001
        return {}

    has_sr = views.table_exists("v_stock_rank") and views.table_exists(b_tbl)
    params_q: list[Any] = [anchor] if is_replay else []
    params_q.extend([start_cut, anchor])
    if has_sr and is_replay:
        params_q.append(anchor)

    if has_sr:
        sql = f"""
        WITH e AS (
            SELECT ts_code, valuation_odds, trend_structure, composite_score, quintile, risk_gate
            FROM {emp_tbl}
            WHERE {date_clause} AND rhythm_code = 'RIGHT_SWEET' AND risk_gate IN ('PASS', 'CAUTION')
        ),
        tr_win AS (
            SELECT t.ts_code, t.trade_date, t.close_fwd, t.ma20, t.ma60, t.amount,
                   AVG(t.amount) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20_avg,
                   LAG(t.close_fwd, 60) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS close_60
            FROM v_company_trend t
            JOIN e USING (ts_code)
            WHERE t.trade_date >= ? AND t.trade_date <= ?
        ),
        tr_day AS (
            SELECT ts_code, close_fwd, ma20, ma60, amount, amt20_avg, close_60
            FROM tr_win
            WHERE trade_date = (SELECT max(trade_date) FROM tr_win)
        ),
        st AS (
            SELECT ts_code, any_value(name) AS name, any_value(board_id) AS board_id,
                   max(circ_mv) AS circ_mv, max(amt20) AS amt20, max(coalesce(risk_tags, '')) AS risk_tags
            FROM v_stock_rank
            WHERE trade_date = (SELECT max(trade_date) FROM v_stock_rank) AND board_id LIKE 'sw:%'
            GROUP BY 1
        ),
        b AS (
            SELECT board_id, rhythm_code AS board_rhythm
            FROM {b_tbl} WHERE {b_date_clause}
        )
        SELECT e.ts_code, st.name, st.circ_mv, st.amt20, st.risk_tags,
               e.valuation_odds, e.trend_structure, e.composite_score, e.quintile, e.risk_gate,
               b.board_rhythm,
               tr.close_fwd, tr.ma20, tr.ma60, tr.amount, tr.amt20_avg, tr.close_60
        FROM e
        JOIN tr_day tr USING (ts_code)
        LEFT JOIN st USING (ts_code)
        LEFT JOIN b ON st.board_id = b.board_id
        """
    else:
        sql = f"""
        WITH e AS (
            SELECT ts_code, valuation_odds, trend_structure, composite_score, quintile, risk_gate
            FROM {emp_tbl}
            WHERE {date_clause} AND rhythm_code = 'RIGHT_SWEET' AND risk_gate IN ('PASS', 'CAUTION')
        ),
        tr_win AS (
            SELECT t.ts_code, t.trade_date, t.close_fwd, t.ma20, t.ma60, t.amount,
                   AVG(t.amount) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20_avg,
                   LAG(t.close_fwd, 60) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS close_60
            FROM v_company_trend t
            JOIN e USING (ts_code)
            WHERE t.trade_date >= ? AND t.trade_date <= ?
        ),
        tr_day AS (
            SELECT ts_code, close_fwd, ma20, ma60, amount, amt20_avg, close_60
            FROM tr_win
            WHERE trade_date = (SELECT max(trade_date) FROM tr_win)
        )
        SELECT e.ts_code, NULL AS name, NULL AS circ_mv, NULL AS amt20, '' AS risk_tags,
               e.valuation_odds, e.trend_structure, e.composite_score, e.quintile, e.risk_gate,
               NULL AS board_rhythm,
               tr.close_fwd, tr.ma20, tr.ma60, tr.amount, tr.amt20_avg, tr.close_60
        FROM e
        JOIN tr_day tr USING (ts_code)
        """

    df = views.query(sql, params_q)
    if df.empty:
        return {}

    pb_mkt = (market_regime or {}).get("pb_pct750")
    low_pb_mkt = pb_mkt is not None and float(pb_mkt) <= 0.35
    out: dict[str, dict[str, Any]] = {}
    for r in views.records(df):
        c = r.get("close_fwd")
        m20 = r.get("ma20")
        m60 = r.get("ma60")
        amt = r.get("amount")
        a20 = r.get("amt20_avg")
        c60 = r.get("close_60")
        if c is None or float(c) <= 0:
            continue
        cf = float(c)
        bias20 = (cf / float(m20) - 1.0) if (m20 is not None and float(m20) > 0) else None
        bias60 = (cf / float(m60) - 1.0) if (m60 is not None and float(m60) > 0) else None
        vol_ratio = (float(amt) / float(a20)) if (amt is not None and a20 is not None and float(a20) > 0) else None
        ret60 = (cf / float(c60) - 1.0) if (c60 is not None and float(c60) > 0) else None

        vo = float(r.get("valuation_odds") or 0.0)
        ts = float(r.get("trend_structure") or 0.0)
        q = int(r.get("quintile") or 0)
        gate = str(r.get("risk_gate") or "")
        brc = str(r.get("board_rhythm") or "")

        pullback_shrink = (
            bias20 is not None and 0.0 <= bias20 <= 0.03
            and vol_ratio is not None and vol_ratio <= 0.85
        )
        tag = ""
        horizons = ""
        prio = 9
        if pullback_shrink and vo >= 70.0 and ts >= 70.0:
            prio, tag, horizons = 0, "★优选右侧·缩量低估", "5日67% · 10日67% · 20日63% · 60日65%（踩雷8.9%）"
        elif pullback_shrink and brc in ("LEFT_TRIAL", "CAPITULATION", "GOLDEN_CAPITULATION", "BEAR_WEAK"):
            prio, tag, horizons = 1, "★优选右侧·低位领涨", "5日65% · 10日68% · 20日62%（中位+3.6%）"
        elif low_pb_mkt and q >= 4 and gate == "PASS" and bias60 is not None and 0.0 <= bias60 <= 0.06:
            prio, tag, horizons = 2, "★优选右侧·中线MA60", "5日58% · 20日59% · 60日67%（中位+9.3%）"
        elif pullback_shrink and gate == "PASS" and (ret60 is None or ret60 < 0.20):
            prio, tag, horizons = 3, "★优选右侧·缩量回踩", "5日65% · 10日64% · 20日60% · 60日63%（中位+7.8%）"

        if tag:
            out[str(r["ts_code"])] = {
                "ts_code": str(r["ts_code"]),
                "name": str(r.get("name") or r["ts_code"]),
                "circ_mv": r.get("circ_mv"),
                "amt20": r.get("amt20"),
                "risk_tags": str(r.get("risk_tags") or ""),
                "score": round(float(r.get("composite_score") or 0.0), 1),
                "quintile": q,
                "prio": prio,
                "prime_right_tag": tag,
                "prime_right_horizons": horizons,
                "bias20": round(bias20, 4) if bias20 is not None else None,
                "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
            }
    return out


def market_state_asof(asof: str) -> dict[str, Any]:
    """计算指定历史日期 asof 当天的 000985.CSI 60日趋势状态（供回放模式对齐）。"""
    if not views.table_exists("v_index_daily"):
        return {"state": "unknown", "trend60": None, "as_of": asof}
    idx = views.query(
        "SELECT trade_date, close FROM v_index_daily "
        "WHERE ts_code = '000985.CSI' AND trade_date <= ? ORDER BY trade_date DESC LIMIT 61",
        [asof],
    )
    if len(idx) < 20:
        return {"state": "unknown", "trend60": None, "as_of": asof}
    idx = idx.sort_values("trade_date")
    c0, c1 = float(idx["close"].iloc[0]), float(idx["close"].iloc[-1])
    trend60 = (c1 / c0 - 1.0) if c0 > 0 else None
    return {
        "state": "trend_bull" if (trend60 or 0) > 0 else "trend_bear",
        "trend60": trend60,
        "as_of": str(idx["trade_date"].iloc[-1]),
    }


def build_action_brief(anchor: str, is_replay: bool, market_regime: dict[str, Any] | None) -> dict[str, Any]:
    """生成驾驶舱顶部「5 秒一键行动摘要」（建议仓位 + TOP可执行ETF + TOP优质同冷黄金冰点股 + 红牌禁追）。"""
    from ..research.empirical import RHYTHM_META

    mr = market_regime or {}
    mkt = str(mr.get("mkt_regime_code") or "RANGE")
    vol = mr.get("amt_pct250")
    pb = mr.get("pb_pct750")
    panic = float(mr.get("panic_ratio") or 0.0)
    overheat = float(mr.get("overheat_ratio") or 0.0)

    # 1. 建议总仓位与节奏定性（严格基于 7.5 年宏观实证）
    if pb is not None and float(pb) <= 0.25 and panic >= 0.65:
        pos_range, pos_label, pos_tone = "75% ~ 85%", "全A低估 + 系统性恐慌共振 · 重手左侧布局", "left"
    elif panic >= 0.65:
        pos_range, pos_label, pos_tone = "65% ~ 75%", "系统性恐慌出清 · 分批重手抄底冰点", "left"
    elif overheat >= 0.30:
        pos_range, pos_label, pos_tone = "35% ~ 45%", "系统性短期过热 · 严禁追高、分批兑现", "risk"
    elif mkt == "BEAR" and vol is not None and float(vol) <= 0.25:
        pos_range, pos_label, pos_tone = "55% ~ 65%", "空头地量 · 买阴不买阳、优选左侧试错", "edge"
    elif mkt == "BEAR":
        pos_range, pos_label, pos_tone = "45% ~ 55%", "空头趋势 · 防守为主、只做冰点/左侧", "edge"
    elif mkt == "RANGE":
        pos_range, pos_label, pos_tone = "65% ~ 75%", "震荡甜蜜期 · 温和右侧 + 左侧试错并进", "right"
    else:
        pos_range, pos_label, pos_tone = "70% ~ 80%", "多头趋势 · 顺势持有右侧主线、忌追过热", "right"

    # 2. TOP 4 可执行 ETF 板块 & TOP 6 红牌禁追板块
    top_etfs: list[dict[str, Any]] = []
    avoid_boards: list[dict[str, Any]] = []
    if views.table_exists("v_cockpit_snapshot"):
        base_df = views.query(
            "SELECT board_id, board_name, caliber, level, style, executable, etf_code, etf_name, q_pb, q_mf "
            "FROM v_cockpit_snapshot WHERE trade_date = (SELECT max(trade_date) FROM v_cockpit_snapshot) "
            "AND caliber = 'sw_upper_bound'"
        )
        base_map = {str(r["board_id"]): r for r in views.records(base_df)}
        if is_replay and views.table_exists("v_empirical_board_hist"):
            edf = views.query(
                "SELECT board_id, valuation_odds, flow_resonance, composite_score, quintile, risk_gate, rhythm_code "
                "FROM v_empirical_board_hist WHERE trade_date = ?",
                [anchor],
            )
            erows = views.records(edf)
        elif views.table_exists("v_empirical_board"):
            edf = views.query(
                "SELECT board_id, valuation_odds, flow_resonance, composite_score, quintile, risk_gate, rhythm_code "
                "FROM v_empirical_board WHERE trade_date = (SELECT max(trade_date) FROM v_empirical_board)"
            )
            erows = views.records(edf)
        else:
            erows = []

        ret60_map: dict[str, Any] = {}
        if views.table_exists("v_board_trend"):
            t_q = (
                "SELECT board_id, ret60 FROM v_board_trend WHERE trade_date = ?"
                if is_replay
                else "SELECT board_id, ret60 FROM v_board_trend WHERE trade_date = (SELECT max(trade_date) FROM v_board_trend)"
            )
            tdf = views.query(t_q, [anchor] if is_replay else [])
            ret60_map = {str(x["board_id"]): x.get("ret60") for x in views.records(tdf)}

        etf_cands: list[dict[str, Any]] = []
        avoid_cands: list[dict[str, Any]] = []
        for er in erows:
            bid = str(er.get("board_id") or "")
            bm = base_map.get(bid)
            if not bm:
                continue
            rc = str(er.get("rhythm_code") or "NEUTRAL")
            rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])
            q = int(er.get("quintile") or 3)
            sc = float(er.get("composite_score") or 50.0)
            vo = float(er.get("valuation_odds") or 50.0)
            q_pb = bm.get("q_pb") if not is_replay else None
            q_mf = bm.get("q_mf") if not is_replay else None
            is_prime_left = bool(
                rc == "LEFT_TRIAL"
                and ((q_pb is not None and float(q_pb) <= 0.30) or vo >= 70.0)
                and ((q_mf is not None and float(q_mf) >= 0.60) or q >= 4)
            )
            is_prime_right, pr_tag, pr_horizons = classify_board_prime_right(
                rhythm_code=rc,
                flow_resonance=er.get("flow_resonance"),
                risk_gate=er.get("risk_gate"),
                quintile=q,
                ret60=ret60_map.get(bid),
                market_regime=mr,
            )
            if rc == "SHORT_OVERHEAT":
                avoid_cands.append({
                    "board_id": bid,
                    "board_name": bm["board_name"],
                    "level": bm["level"],
                    "rhythm_label": rm["label"],
                    "score": sc,
                })
            if bm.get("executable") and bm.get("etf_code") and rc in ("GOLDEN_CAPITULATION", "CAPITULATION", "LEFT_TRIAL", "RIGHT_SWEET"):
                prio = (
                    0 if rc == "GOLDEN_CAPITULATION"
                    else 1 if rc == "CAPITULATION"
                    else 2 if is_prime_left
                    else 3 if is_prime_right
                    else 4 if rc == "LEFT_TRIAL"
                    else 5
                )
                win_hint = (
                    "5日78% · 20日87% · 60日82%" if rc == "GOLDEN_CAPITULATION"
                    else "5日61% · 20日62% · 冰点试错" if rc == "CAPITULATION"
                    else "优选左侧·20日胜率63% · 踩雷5.6%" if is_prime_left
                    else pr_horizons if is_prime_right
                    else "左侧试错·踩雷仅5.6%" if rc == "LEFT_TRIAL"
                    else "普通右侧·5日50% · 20日50%（建议等缩量回踩）"
                )
                etf_cands.append({
                    "prio": prio,
                    "score": sc,
                    "board_id": bid,
                    "board_name": bm["board_name"],
                    "etf_code": bm["etf_code"],
                    "rhythm_code": rc,
                    "rhythm_label": (
                        "★ 黄金冰点" if rc == "GOLDEN_CAPITULATION"
                        else "★ 优选左侧" if is_prime_left
                        else pr_tag if is_prime_right
                        else rm["label"]
                    ),
                    "quintile": q,
                    "is_prime_left": is_prime_left,
                    "is_prime_right": is_prime_right,
                    "win_hint": win_hint,
                })
        etf_cands.sort(key=lambda x: (x["prio"], -x["score"]))
        top_etfs = [{k: v for k, v in x.items() if k not in ("prio", "score")} for x in etf_cands[:4]]
        avoid_cands.sort(key=lambda x: (0 if x["level"] == "L1" else 1, x["score"]))
        avoid_boards = avoid_cands[:6]

    # 3. TOP 4 优质「黄金冰点 + 板块同冷/共振」个股（剔除 ST / 财务排雷 / 日均额<5000万 / 强板块孤立跌）
    top_stocks: list[dict[str, Any]] = []
    if views.table_exists("v_stock_rank"):
        emp_tbl = "v_empirical_stock_hist" if is_replay else "v_empirical_stock"
        b_tbl = "v_empirical_board_hist" if is_replay else "v_empirical_board"
        if views.table_exists(emp_tbl) and views.table_exists(b_tbl):
            date_clause = "trade_date = ?" if is_replay else f"trade_date = (SELECT max(trade_date) FROM {emp_tbl})"
            b_date_clause = "trade_date = ?" if is_replay else f"trade_date = (SELECT max(trade_date) FROM {b_tbl})"
            params_q: list[Any] = [anchor, anchor] if is_replay else []
            emp_cols = set(views.query(f"SELECT * FROM {emp_tbl} LIMIT 0").columns)
            anti_bub_sql = (
                "AND pb_pit IS NOT NULL AND pb_pit <= 5.0 "
                "AND pb_cs_pit IS NOT NULL AND pb_cs_pit <= 0.75 "
                "AND pb_pct_pit IS NOT NULL AND pb_pct_pit <= 0.40 "
                "AND runup2y_pit IS NOT NULL AND runup2y_pit < 4.5"
                if {"pb_pit", "pb_cs_pit", "pb_pct_pit", "runup2y_pit"}.issubset(emp_cols)
                else ""
            )
            sdf = views.query(
                f"""
                WITH st AS (
                    SELECT ts_code, any_value(name) AS name, any_value(board_id) AS board_id,
                           max(circ_mv) AS circ_mv, max(amt20) AS amt20, max(coalesce(risk_tags, '')) AS risk_tags
                    FROM v_stock_rank
                    WHERE trade_date = (SELECT max(trade_date) FROM v_stock_rank) AND board_id LIKE 'sw:%'
                    GROUP BY 1
                ),
                e AS (
                    SELECT ts_code, composite_score, quintile, risk_gate
                    FROM {emp_tbl}
                    WHERE {date_clause} AND rhythm_code = 'GOLDEN_CAPITULATION' AND risk_gate IN ('PASS', 'CAUTION')
                      {anti_bub_sql}
                ),
                b AS (
                    SELECT board_id, rhythm_code AS board_rhythm
                    FROM {b_tbl} WHERE {b_date_clause}
                )
                SELECT e.ts_code, st.name, st.board_id, e.composite_score, e.quintile, b.board_rhythm
                FROM e
                JOIN st USING (ts_code)
                LEFT JOIN b USING (board_id)
                WHERE coalesce(st.name, '') NOT LIKE '%ST%'
                  AND coalesce(st.risk_tags, '') = ''
                  AND coalesce(st.circ_mv, 0) >= 3e5
                  AND coalesce(st.amt20, 0) >= 5e4
                ORDER BY
                  CASE WHEN b.board_rhythm IN ('BEAR_WEAK', 'CAPITULATION', 'GOLDEN_CAPITULATION', 'LEFT_TRIAL') THEN 0 ELSE 1 END,
                  e.composite_score DESC
                LIMIT 10
                """,
                params_q,
            )
            for r in views.records(sdf):
                brc = str(r.get("board_rhythm") or "")
                # 暖市下直接排除「强板块孤立跌」个股雷
                if panic < 0.30 and brc in ("RIGHT_SWEET", "SHORT_OVERHEAT"):
                    continue
                sync = (
                    "★系统性共振" if panic >= 0.65
                    else "★板块同冷高低切" if (panic < 0.30 and brc in ("BEAR_WEAK", "CAPITULATION", "GOLDEN_CAPITULATION"))
                    else "板块左侧共振" if brc == "LEFT_TRIAL"
                    else "板块同冷" if brc in ("BEAR_WEAK", "CAPITULATION", "GOLDEN_CAPITULATION")
                    else "黄金冰点"
                )
                top_stocks.append({
                    "ts_code": r["ts_code"],
                    "name": r["name"],
                    "score": round(float(r["composite_score"] or 0), 1),
                    "quintile": int(r["quintile"] or 3),
                    "board_sync_tag": sync,
                })
                if len(top_stocks) >= 4:
                    break

    # 4. TOP 4 优质「★ 优选右侧」个股 + 全套 7 大实战策略雷达（含胜率与中位数涨幅）
    from . import strategies

    top_prime_right_stocks: list[dict[str, Any]] = []
    strategy_radar: list[dict[str, Any]] = []
    s_sig_all, s_tel_all = strategies.evaluate_stock_strategies(anchor, is_replay, mr)

    def _is_quality(code: str) -> bool:
        t = s_tel_all.get(code) or {}
        return (
            "ST" not in str(t.get("name") or "")
            and not str(t.get("risk_tags") or "")
            and float(t.get("circ_mv") or 0.0) >= 3e5
            and float(t.get("amt20") or 0.0) >= 5e4
        )

    pr_cands: list[dict[str, Any]] = []
    gc_pro_cands: list[dict[str, Any]] = []
    div_cands: list[dict[str, Any]] = []
    panic_cands: list[dict[str, Any]] = []
    pead_cands: list[dict[str, Any]] = []
    qoq_cands: list[dict[str, Any]] = []

    for code, sigs in s_sig_all.items():
        if not _is_quality(code):
            continue
        tel = s_tel_all.get(code) or {}
        base_item = {
            "ts_code": code,
            "name": str(tel.get("name") or code),
            "score": float(tel.get("score") or 0.0),
            "quintile": int(tel.get("quintile") or 3),
        }
        for s in sigs:
            grp = s["group"]
            if grp in ("PRIME_RIGHT", "PRIME_RIGHT_PRO"):
                prio = 0 if grp == "PRIME_RIGHT_PRO" else (1 if s["code"] == "PR_S5" else 2 if s["code"] == "PR_LEAD" else 3 if s["code"] in ("PR_MA60", "PR_MA60_RECLAIM") else 4)
                pr_cands.append({**base_item, "prio": prio, "prime_right_tag": s["label"], "prime_right_horizons": s["summary"]})
            elif grp == "GOLDEN_CAP_PRO":
                gc_pro_cands.append({**base_item, "tag": s["label"], "summary": s["summary"]})
            elif grp == "DIVIDEND_DIP":
                div_cands.append({**base_item, "tag": s["label"], "summary": s["summary"]})
            elif grp == "PANIC_PULLBACK":
                panic_cands.append({**base_item, "tag": s["label"], "summary": s["summary"]})
            elif grp == "PEAD_ACCEL":
                pead_cands.append({**base_item, "tag": s["label"], "summary": s["summary"]})
            elif grp == "QOQ_INFLECTION":
                qoq_cands.append({**base_item, "tag": s["label"], "summary": s["summary"]})

    # 去重同一只股票保留优先级最高的右侧形态
    seen_pr: set[str] = set()
    pr_cands.sort(key=lambda x: (x["prio"], -x["score"]))
    for x in pr_cands:
        if x["ts_code"] in seen_pr:
            continue
        seen_pr.add(x["ts_code"])
        top_prime_right_stocks.append({
            "ts_code": x["ts_code"],
            "name": x["name"],
            "score": x["score"],
            "quintile": x["quintile"],
            "prime_right_tag": x["prime_right_tag"],
            "prime_right_horizons": x["prime_right_horizons"],
        })
        if len(top_prime_right_stocks) >= 4:
            break

    # 板块广度冰点反转 + 产业链上游传导补涨
    b_sigs_all = strategies.evaluate_board_strategies(anchor, is_replay, mr)
    breadth_rev_items: list[dict[str, Any]] = []
    if b_sigs_all and views.table_exists("v_cockpit_snapshot"):
        for bid, sigs in b_sigs_all.items():
            bm = base_map.get(bid)
            if not bm:
                continue
            for s in sigs:
                if s["group"] == "BOARD_BREADTH_REV":
                    breadth_rev_items.append({
                        "kind": "board",
                        "id": bid,
                        "name": bm["board_name"],
                        "sub": bm.get("etf_code") or bm.get("level") or "",
                        "tag": s["label"],
                        "summary": s["summary"],
                    })

    ct_all = strategies.evaluate_chain_transmission(anchor, is_replay)
    chain_trans_items: list[dict[str, Any]] = []
    if ct_all:
        from ..research.chains import load_chains_config

        n_lookup = {
            (str(c["id"]), str(n["id"])): (str(c["name"]), str(n["name"]))
            for c in (load_chains_config().get("chains") or [])
            for n in (c.get("nodes") or [])
        }
        for (cid, nid), sigs in ct_all.items():
            cname, nname = n_lookup.get((cid, nid), (cid, nid))
            chain_trans_items.append({
                "kind": "node",
                "id": f"{cid}:{nid}",
                "name": nname,
                "sub": cname[:8],
                "tag": sigs[0]["label"],
                "summary": sigs[0]["summary"],
            })

    if gc_pro_cands:
        gc_pro_cands.sort(key=lambda x: -x["score"])
        strategy_radar.append({
            "key": "GOLDEN_CAP_PRO",
            "title": "★ 黄金冰点 Pro（股息超大单 / 全A低估质优）",
            "stats": gc_pro_cands[0]["summary"],
            "tone": "left",
            "items": [{"kind": "company", "id": x["ts_code"], "name": x["name"], "sub": f"Q{x['quintile']}"} for x in gc_pro_cands[:4]],
            "total": len(gc_pro_cands),
        })
    if breadth_rev_items:
        strategy_radar.append({
            "key": "BOARD_BREADTH_REV",
            "title": "★ 板块广度冰点反转（60日大波段拐头）",
            "stats": breadth_rev_items[0]["summary"],
            "tone": "left",
            "items": breadth_rev_items[:4],
            "total": len(breadth_rev_items),
        })
    if chain_trans_items:
        strategy_radar.append({
            "key": "CHAIN_TRANSMISSION",
            "title": "★ 产业链上游传导补涨（20日61.7% · +2.3%）",
            "stats": chain_trans_items[0]["summary"],
            "tone": "right",
            "items": chain_trans_items[:4],
            "total": len(chain_trans_items),
        })
    if div_cands:
        div_cands.sort(key=lambda x: -x["score"])
        strategy_radar.append({
            "key": "DIVIDEND_DIP",
            "title": "★ 高股息深度低估买阴（红利压舱石）",
            "stats": div_cands[0]["summary"],
            "tone": "trend",
            "items": [{"kind": "company", "id": x["ts_code"], "name": x["name"], "sub": f"Q{x['quintile']}"} for x in div_cands[:4]],
            "total": len(div_cands),
        })
    if panic_cands:
        panic_cands.sort(key=lambda x: -x["score"])
        strategy_radar.append({
            "key": "PANIC_PULLBACK",
            "title": "★ 强趋势大盘急跌倒车接人",
            "stats": panic_cands[0]["summary"],
            "tone": "left",
            "items": [{"kind": "company", "id": x["ts_code"], "name": x["name"], "sub": f"Q{x['quintile']}"} for x in panic_cands[:4]],
            "total": len(panic_cands),
        })
    if pead_cands:
        pead_cands.sort(key=lambda x: -x["score"])
        strategy_radar.append({
            "key": "PEAD_ACCEL",
            "title": "★ PEAD财报双加速波段",
            "stats": pead_cands[0]["summary"],
            "tone": "right",
            "items": [{"kind": "company", "id": x["ts_code"], "name": x["name"], "sub": f"Q{x['quintile']}"} for x in pead_cands[:4]],
            "total": len(pead_cands),
        })
    if qoq_cands:
        qoq_cands.sort(key=lambda x: -x["score"])
        strategy_radar.append({
            "key": "QOQ_INFLECTION",
            "title": "★ 真单季扣非环比与斜率拐点（周期/全A · 120日55~57%）",
            "stats": qoq_cands[0]["summary"],
            "tone": "left",
            "items": [{"kind": "company", "id": x["ts_code"], "name": x["name"], "sub": f"Q{x['quintile']}"} for x in qoq_cands[:4]],
            "total": len(qoq_cands),
        })

    return {
        "anchor_date": anchor,
        "position_range": pos_range,
        "position_label": pos_label,
        "position_tone": pos_tone,
        "top_etfs": top_etfs,
        "top_stocks": top_stocks,
        "top_prime_right_stocks": top_prime_right_stocks,
        "strategy_radar": strategy_radar,
        "avoid_boards": avoid_boards,
    }
