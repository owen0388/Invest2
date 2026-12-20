"""商品期货周期先导雷达只读 API（全 DuckDB SELECT，零写入）。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from fastapi import HTTPException

from ..research.commodity import (
    COMMODITY_INVENTORY_METHODOLOGY,
    COMMODITY_SIGNAL_VERSION,
    get_commodity_signal_meta,
    load_commodity_config,
)
from ..research.empirical import RHYTHM_META
from . import discipline as dc
from . import replay as rp
from . import views


def _evaluate_pair_signals(
    f_row: dict[str, Any],
    s_row: dict[str, Any] | None,
    signal_meta: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """基于版本化实证规则判定单对 (期货, 映射周期股) 当日触发的共振/逃顶信号。"""
    if not s_row:
        return []
    smeta = signal_meta if signal_meta is not None else get_commodity_signal_meta()
    pct2y = f_row.get("pct_2y")
    above_ma20 = bool(f_row.get("above_ma20"))
    ma20_up = bool(f_row.get("ma20_up"))
    f_ret5 = f_row.get("ret5")
    f_ret10 = f_row.get("ret10")

    rc = str(s_row.get("rhythm_code") or "")
    val = s_row.get("valuation_odds")
    s_ret20 = s_row.get("s_ret20")
    s_ret60 = s_row.get("s_ret60")

    sigs: list[dict[str, Any]] = []

    # 1. 高位逃顶警报（最高优先级）
    phys_code = str(f_row.get("phys_code") or "NEUTRAL")
    phys_label = str(f_row.get("phys_label") or "")
    phys_summary = str(f_row.get("phys_summary") or "")
    phys_note = f" ｜ 可交割/近端:{phys_label}({phys_summary})" if phys_label and phys_summary else ""
    if (
        pct2y is not None and float(pct2y) >= 0.75
        and (not above_ma20)
        and f_ret10 is not None and float(f_ret10) <= -0.03
        and (
            (s_ret20 is not None and float(s_ret20) > 0.05)
            or (s_ret60 is not None and float(s_ret60) > 0.15)
        )
    ):
        meta = smeta["HIGH_TOP_ESCAPE"]
        sigs.append({
            "code": meta["code"],
            "label": meta["label"],
            "short_label": meta["short_label"],
            "tone": meta["tone"],
            "kind": meta["kind"],
            "proof": (
                f"期货2年分位 {float(pct2y)*100:.0f}% 跌破MA20（10日 {float(f_ret10)*100:+.1f}%）"
                f" + 个股高位（20日 {(s_ret20 or 0)*100:+.1f}% / 60日 {(s_ret60 or 0)*100:+.1f}%）{phys_note}"
            ),
            "horizon_text": meta["horizon_text"],
            "stats": meta["stats"],
            "signal_version": meta.get("signal_version", COMMODITY_SIGNAL_VERSION),
            "phys_code": phys_code,
            "oversupply_warn": False,
        })

    # 2. 股期双冰点共振
    if (
        rc in ("CAPITULATION", "GOLDEN_CAPITULATION")
        and pct2y is not None and float(pct2y) <= 0.30
    ):
        meta = smeta["DOUBLE_ICE"]
        sigs.append({
            "code": meta["code"],
            "label": meta["label"],
            "short_label": meta["short_label"],
            "tone": meta["tone"],
            "kind": meta["kind"],
            "proof": (
                f"个股触发{RHYTHM_META.get(rc, {}).get('label', '冰点')}"
                f" + 关联期货处于2年低位 {float(pct2y)*100:.0f}% 分位{phys_note}"
            ),
            "horizon_text": meta["horizon_text"],
            "stats": meta["stats"],
            "signal_version": meta.get("signal_version", COMMODITY_SIGNAL_VERSION),
            "phys_code": phys_code,
            "oversupply_warn": phys_code == "OVERSUPPLY",
        })

    # 3. 期货低位第1浪起爆
    if (
        pct2y is not None and float(pct2y) <= 0.30
        and above_ma20 and ma20_up
        and f_ret10 is not None and float(f_ret10) >= 0.03
        and val is not None and float(val) >= 65.0
        and rc != "SHORT_OVERHEAT"
    ):
        meta = smeta["LOW_WAVE1_BREAK"]
        sigs.append({
            "code": meta["code"],
            "label": meta["label"],
            "short_label": meta["short_label"],
            "tone": "warn" if phys_code == "OVERSUPPLY" else meta["tone"],
            "kind": meta["kind"],
            "proof": (
                f"期货2年低位 {float(pct2y)*100:.0f}% 站稳MA20向上（10日 {float(f_ret10)*100:+.1f}%）"
                f" + 股票估值分位 {float(val):.0f} 且未过热{phys_note}"
            ),
            "horizon_text": meta["horizon_text"],
            "stats": meta["stats"],
            "signal_version": meta.get("signal_version", COMMODITY_SIGNAL_VERSION),
            "phys_code": phys_code,
            "oversupply_warn": phys_code == "OVERSUPPLY",
        })

    # 4. 商品极寒底反转
    if (
        pct2y is not None and float(pct2y) <= 0.10
        and f_ret5 is not None and float(f_ret5) > 0.005
        and val is not None and float(val) >= 60.0
    ):
        meta = smeta["EXTREME_BOTTOM_TURN"]
        sigs.append({
            "code": meta["code"],
            "label": meta["label"],
            "short_label": meta["short_label"],
            "tone": meta["tone"],
            "kind": meta["kind"],
            "proof": (
                f"期货2年极寒 {float(pct2y)*100:.0f}% 分位且5日转阳 {float(f_ret5)*100:+.1f}%"
                f" + 股票估值分位 {float(val):.0f}{phys_note}"
            ),
            "horizon_text": meta["horizon_text"],
            "stats": meta["stats"],
            "signal_version": meta.get("signal_version", COMMODITY_SIGNAL_VERSION),
            "phys_code": phys_code,
            "oversupply_warn": phys_code == "OVERSUPPLY",
        })

    return sigs


def _fetch_stock_state_at_date(
    ts_codes: list[str],
    eff_date: str,
    *,
    need_future: bool = False,
) -> dict[str, dict[str, Any]]:
    """一次批量查询映射周期股在 eff_date 当天的价格、20/60日涨跌、估值分位、节奏与（可选）未来复盘收益。"""
    if not ts_codes:
        return {}
    ph = ",".join("?" for _ in ts_codes)
    out: dict[str, dict[str, Any]] = {c: {"ts_code": c} for c in ts_codes}

    # 1. 个股近期走势（近 65 交易日算 5/20/60 日涨幅 + 最新收盘）
    if views.table_exists("v_company_trend"):
        df_tr = views.query(
            f"SELECT ts_code, trade_date, close_fwd FROM ("
            f"  SELECT ts_code, trade_date, close_fwd, "
            f"         row_number() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) AS rn "
            f"  FROM v_company_trend WHERE ts_code IN ({ph}) AND trade_date <= ?"
            f") WHERE rn <= 62 ORDER BY ts_code, trade_date",
            [*ts_codes, eff_date],
        )
        if not df_tr.empty:
            for sc, g in df_tr.groupby("ts_code", sort=False):
                g = g.reset_index(drop=True)
                last = g.iloc[-1]
                cf = float(last["close_fwd"]) if pd.notna(last["close_fwd"]) else None
                out[sc]["stock_trade_date"] = str(last["trade_date"])
                out[sc]["close"] = cf
                out[sc]["close_fwd"] = cf
                if cf and cf > 0:
                    n = len(g)
                    if n >= 6 and pd.notna(g["close_fwd"].iloc[-6]) and float(g["close_fwd"].iloc[-6]) > 0:
                        out[sc]["s_ret5"] = cf / float(g["close_fwd"].iloc[-6]) - 1.0
                    if n >= 21 and pd.notna(g["close_fwd"].iloc[-21]) and float(g["close_fwd"].iloc[-21]) > 0:
                        out[sc]["s_ret20"] = cf / float(g["close_fwd"].iloc[-21]) - 1.0
                    if n >= 61 and pd.notna(g["close_fwd"].iloc[-61]) and float(g["close_fwd"].iloc[-61]) > 0:
                        out[sc]["s_ret60"] = cf / float(g["close_fwd"].iloc[-61]) - 1.0

        # 历史回放未来真实走势验证（T+5 / T+20）
        if need_future:
            df_fut = views.query(
                f"SELECT ts_code, trade_date, close_fwd FROM ("
                f"  SELECT ts_code, trade_date, close_fwd, "
                f"         row_number() OVER (PARTITION BY ts_code ORDER BY trade_date ASC) AS rn "
                f"  FROM v_company_trend WHERE ts_code IN ({ph}) AND trade_date > ?"
                f") WHERE rn <= 20 ORDER BY ts_code, trade_date",
                [*ts_codes, eff_date],
            )
            if not df_fut.empty:
                for sc, g in df_fut.groupby("ts_code", sort=False):
                    base_cf = out.get(sc, {}).get("close_fwd")
                    if not base_cf or base_cf <= 0:
                        continue
                    g = g.reset_index(drop=True)
                    if len(g) >= 5 and pd.notna(g["close_fwd"].iloc[4]):
                        out[sc]["fwd5_ret"] = float(g["close_fwd"].iloc[4]) / float(base_cf) - 1.0
                    if len(g) >= 20 and pd.notna(g["close_fwd"].iloc[19]):
                        out[sc]["fwd20_ret"] = float(g["close_fwd"].iloc[19]) / float(base_cf) - 1.0

    # 2. 个股实证四维分位与节奏状态
    if views.table_exists("v_empirical_stock_hist"):
        df_eh = views.query(
            f"SELECT ts_code, trade_date, valuation_odds, fundamental_accel, composite_score, rhythm_code, risk_gate "
            f"FROM ("
            f"  SELECT ts_code, trade_date, valuation_odds, fundamental_accel, composite_score, rhythm_code, risk_gate, "
            f"         row_number() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) AS rn "
            f"  FROM v_empirical_stock_hist WHERE ts_code IN ({ph}) AND trade_date <= ?"
            f") WHERE rn = 1",
            [*ts_codes, eff_date],
        )
        for r in views.records(df_eh):
            sc = str(r["ts_code"])
            rc = str(r.get("rhythm_code") or "NEUTRAL")
            rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])
            out[sc].update({
                "valuation_odds": r.get("valuation_odds"),
                "fundamental_accel": r.get("fundamental_accel"),
                "composite_score": r.get("composite_score"),
                "rhythm_code": rc,
                "rhythm_label": rm["label"],
                "rhythm_tone": rm["tone"],
                "risk_gate": r.get("risk_gate"),
            })

    return out


def list_commodities_payload(
    as_of: str | None = None,
    show_future: bool = False,
) -> dict[str, Any]:
    """构建 GET /api/commodities 完整响应。"""
    signal_meta = get_commodity_signal_meta()
    if not views.table_exists("v_commodity_trend") or not views.table_exists("v_commodity_map"):
        return {
            "anchor_date": None,
            "is_replay": False,
            "show_future": False,
            "signal_version": COMMODITY_SIGNAL_VERSION,
            "inventory_methodology": COMMODITY_INVENTORY_METHODOLOGY,
            "total_commodities": 0,
            "total_links": 0,
            "signal_meta": signal_meta,
            "radar": {k: [] for k in signal_meta},
            "groups": [],
            "commodities": [],
            "benchmark_disclaimer": dc.BENCHMARK_DISCLAIMER,
            "disclaimer": dc.DISCLAIMER,
            "percentile_hint": dc.PERCENTILE_HINT,
        }

    eff_date, _latest_date, is_replay = rp.resolve_asof(as_of)
    if not eff_date:
        m = views.query("SELECT max(trade_date) AS d FROM v_commodity_trend")
        eff_date = str(m["d"].iloc[0]) if not m.empty and pd.notna(m["d"].iloc[0]) else ""

    # 每个品种取 <= eff_date 的最新一日（防止个别品种停盘或刚上市丢失）
    df_f = views.query(
        "SELECT * FROM ("
        "  SELECT *, row_number() OVER (PARTITION BY fut_code ORDER BY trade_date DESC) AS rn "
        "  FROM v_commodity_trend WHERE trade_date <= ?"
        ") WHERE rn = 1",
        [eff_date],
    )
    fut_rows = {str(r["fut_code"]): r for r in views.records(df_f)}

    df_m = views.query("SELECT * FROM v_commodity_map ORDER BY commodity_order, stock_rank")
    map_rows = views.records(df_m)

    all_scodes = sorted({str(r["ts_code"]) for r in map_rows})
    stock_state = _fetch_stock_state_at_date(
        all_scodes, eff_date, need_future=bool(is_replay and show_future),
    )

    cfg = load_commodity_config()
    group_order = cfg.get("groups") or []

    # 组装每个商品及其映射周期股
    by_code: dict[str, dict[str, Any]] = {}
    radar: dict[str, list[dict[str, Any]]] = {k: [] for k in signal_meta}

    for mr in map_rows:
        fc = str(mr["fut_code"])
        if fc not in fut_rows:
            continue
        f_row = fut_rows[fc]
        if fc not in by_code:
            by_code[fc] = {
                "fut_code": fc,
                "fut_name": str(mr["fut_name"]),
                "fut_group": str(mr["fut_group"]),
                "unit": str(mr.get("unit") or ""),
                "impact_note": str(mr.get("impact_note") or ""),
                "commodity_order": int(mr.get("commodity_order") or 0),
                "trade_date": str(f_row.get("trade_date") or eff_date),
                "px": f_row.get("px"),
                "ma20": f_row.get("ma20"),
                "ma60": f_row.get("ma60"),
                "above_ma20": bool(f_row.get("above_ma20")),
                "above_ma60": bool(f_row.get("above_ma60")),
                "ma20_up": bool(f_row.get("ma20_up")),
                "ret1": f_row.get("ret1"),
                "ret5": f_row.get("ret5"),
                "ret10": f_row.get("ret10"),
                "ret20": f_row.get("ret20"),
                "ret60": f_row.get("ret60"),
                "pct_1y": f_row.get("pct_1y"),
                "pct_2y": f_row.get("pct_2y"),
                "dist_ma20": f_row.get("dist_ma20"),
                "ma_state": str(f_row.get("ma_state") or ""),
                "fut_signal_code": str(f_row.get("fut_signal_code") or "NEUTRAL"),
                "fut_signal_label": str(f_row.get("fut_signal_label") or "常态震荡"),
                "fut_signal_tone": str(f_row.get("fut_signal_tone") or "muted"),
                "wsr_vol": f_row.get("wsr_vol"),
                "wsr_unit": str(f_row.get("wsr_unit") or ""),
                "wsr_pct_1y": f_row.get("wsr_pct_1y"),
                "wsr_chg20": f_row.get("wsr_chg20"),
                "wsr_cliff_20d": bool(f_row.get("wsr_cliff_20d")) if f_row.get("wsr_cliff_20d") is not None else False,
                "basis_pct": f_row.get("basis_pct"),
                "deliverable_inventory_state": str(f_row.get("deliverable_inventory_state") or "NO_RECEIPT_DATA"),
                "deliverable_inventory_label": str(f_row.get("deliverable_inventory_label") or "无交易所注册仓单"),
                "near_term_pricing_state": str(f_row.get("near_term_pricing_state") or "ILLIQUID_OR_SAME"),
                "near_term_pricing_label": str(f_row.get("near_term_pricing_label") or "同月或低流动未定"),
                "industry_inventory_state": str(f_row.get("industry_inventory_state") or "UNKNOWN"),
                "industry_inventory_label": str(f_row.get("industry_inventory_label") or "未接入(未知)"),
                "phys_code": str(f_row.get("phys_code") or "NEUTRAL"),
                "phys_label": str(f_row.get("phys_label") or "中性/分歧"),
                "phys_tone": str(f_row.get("phys_tone") or "muted"),
                "phys_summary": str(f_row.get("phys_summary") or ""),
                "signal_version": str(f_row.get("signal_version") or COMMODITY_SIGNAL_VERSION),
                "vol": f_row.get("vol"),
                "oi": f_row.get("oi"),
                "stocks": [],
                "pair_signal_codes": [],
            }

        sc = str(mr["ts_code"])
        st = stock_state.get(sc, {})
        pair_sigs = _evaluate_pair_signals(f_row, st, signal_meta)
        stock_entry = {
            "ts_code": sc,
            "stock_name": str(mr.get("stock_name") or sc),
            "sw_l3": str(mr.get("sw_l3") or ""),
            "mainbz_product": str(mr.get("mainbz_product") or ""),
            "mainbz_rev_pct": mr.get("mainbz_rev_pct"),
            "corr_20d": mr.get("corr_20d"),
            "close": st.get("close"),
            "s_ret5": st.get("s_ret5"),
            "s_ret20": st.get("s_ret20"),
            "s_ret60": st.get("s_ret60"),
            "valuation_odds": st.get("valuation_odds"),
            "composite_score": st.get("composite_score"),
            "rhythm_code": st.get("rhythm_code"),
            "rhythm_label": st.get("rhythm_label"),
            "rhythm_tone": st.get("rhythm_tone"),
            "risk_gate": st.get("risk_gate"),
            "fwd5_ret": st.get("fwd5_ret"),
            "fwd20_ret": st.get("fwd20_ret"),
            "signals": pair_sigs,
        }
        by_code[fc]["stocks"].append(stock_entry)

        for sig in pair_sigs:
            scode = sig["code"]
            if scode not in by_code[fc]["pair_signal_codes"]:
                by_code[fc]["pair_signal_codes"].append(scode)
            radar[scode].append({
                "fut_code": fc,
                "fut_name": str(mr["fut_name"]),
                "fut_group": str(mr["fut_group"]),
                "fut_px": f_row.get("px"),
                "fut_unit": str(mr.get("unit") or ""),
                "fut_pct_2y": f_row.get("pct_2y"),
                "fut_ret5": f_row.get("ret5"),
                "fut_ret10": f_row.get("ret10"),
                "fut_ret20": f_row.get("ret20"),
                "ts_code": sc,
                "stock_name": str(mr.get("stock_name") or sc),
                "mainbz_product": str(mr.get("mainbz_product") or ""),
                "mainbz_rev_pct": mr.get("mainbz_rev_pct"),
                "corr_20d": mr.get("corr_20d"),
                "close": st.get("close"),
                "s_ret20": st.get("s_ret20"),
                "s_ret60": st.get("s_ret60"),
                "valuation_odds": st.get("valuation_odds"),
                "rhythm_label": st.get("rhythm_label"),
                "fwd5_ret": st.get("fwd5_ret"),
                "fwd20_ret": st.get("fwd20_ret"),
                "deliverable_inventory_state": str(f_row.get("deliverable_inventory_state") or "NO_RECEIPT_DATA"),
                "near_term_pricing_state": str(f_row.get("near_term_pricing_state") or "ILLIQUID_OR_SAME"),
                "industry_inventory_state": str(f_row.get("industry_inventory_state") or "UNKNOWN"),
                "phys_code": str(f_row.get("phys_code") or "NEUTRAL"),
                "phys_label": str(f_row.get("phys_label") or "中性/分歧"),
                "phys_tone": str(f_row.get("phys_tone") or "muted"),
                "phys_summary": str(f_row.get("phys_summary") or ""),
                "oversupply_warn": bool(sig.get("oversupply_warn")),
                "proof": sig["proof"],
            })

    # 雷达卡片内按相关性与估值/跌幅排序并去重同股保留相关性最高品种
    for scode, items in radar.items():
        if scode == "HIGH_TOP_ESCAPE":
            items.sort(key=lambda x: (-(x.get("fut_pct_2y") or 0), -(x.get("s_ret60") or 0)))
        else:
            items.sort(key=lambda x: (-(x.get("corr_20d") or 0), -(x.get("valuation_odds") or 0)))

    commodities_list = sorted(by_code.values(), key=lambda x: x["commodity_order"])

    # 按 8 大板块分组
    groups_map: dict[str, list[dict[str, Any]]] = {}
    for c in commodities_list:
        groups_map.setdefault(c["fut_group"], []).append(c)
    ordered_group_names = [g for g in group_order if g in groups_map] + [
        g for g in groups_map if g not in group_order
    ]
    groups = [
        {"group": g, "count": len(groups_map[g]), "items": groups_map[g]}
        for g in ordered_group_names
    ]

    return {
        "anchor_date": eff_date,
        "replay_asof": eff_date if is_replay else None,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(eff_date) if eff_date else "",
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "inventory_methodology": COMMODITY_INVENTORY_METHODOLOGY,
        "total_commodities": len(commodities_list),
        "total_links": len(map_rows),
        "unique_stocks": len(all_scodes),
        "signal_meta": signal_meta,
        "radar": radar,
        "groups": groups,
        "commodities": commodities_list,
        "benchmark_disclaimer": dc.BENCHMARK_DISCLAIMER,
        "disclaimer": dc.DISCLAIMER,
        "percentile_hint": dc.PERCENTILE_HINT,
    }


def commodity_detail_payload(
    fut_code: str,
    *,
    days: int = 360,
    stock_code: str | None = None,
    as_of: str | None = None,
    show_future: bool = False,
) -> dict[str, Any]:
    """构建 GET /api/commodities/{fut_code}：期货主连趋势 + 选定映射股票同屏对照数据。"""
    if not views.table_exists("v_commodity_trend") or not views.table_exists("v_commodity_map"):
        raise HTTPException(status_code=503, detail="商品周期快照尚未构建")

    code = fut_code.strip().upper()
    eff_date, _latest_date, is_replay = rp.resolve_asof(as_of)
    if not eff_date:
        m = views.query("SELECT max(trade_date) AS d FROM v_commodity_trend WHERE fut_code = ?", [code])
        eff_date = str(m["d"].iloc[0]) if not m.empty and pd.notna(m["d"].iloc[0]) else ""

    end_date = None if (is_replay and show_future) else (eff_date if is_replay else None)
    if end_date:
        df_t = views.query(
            "SELECT * FROM v_commodity_trend WHERE fut_code = ? AND trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            [code, end_date, days],
        )
    else:
        df_t = views.query(
            "SELECT * FROM v_commodity_trend WHERE fut_code = ? "
            "ORDER BY trade_date DESC LIMIT ?",
            [code, days],
        )
    if df_t.empty:
        raise HTTPException(status_code=404, detail=f"未找到商品期货品种: {code}")

    df_t = df_t.sort_values("trade_date").reset_index(drop=True)
    trend = views.records(df_t)

    df_m = views.query(
        "SELECT * FROM v_commodity_map WHERE fut_code = ? ORDER BY stock_rank",
        [code],
    )
    map_rows = views.records(df_m)
    scodes = [str(r["ts_code"]) for r in map_rows]
    stock_state = _fetch_stock_state_at_date(
        scodes, eff_date, need_future=bool(is_replay and show_future),
    )

    latest_f = next((r for r in reversed(trend) if str(r["trade_date"]) <= eff_date), trend[-1])
    signal_meta = get_commodity_signal_meta()
    stocks: list[dict[str, Any]] = []
    for mr in map_rows:
        sc = str(mr["ts_code"])
        st = stock_state.get(sc, {})
        pair_sigs = _evaluate_pair_signals(latest_f, st, signal_meta)
        stocks.append({
            "ts_code": sc,
            "stock_name": str(mr.get("stock_name") or sc),
            "sw_l3": str(mr.get("sw_l3") or ""),
            "mainbz_product": str(mr.get("mainbz_product") or ""),
            "mainbz_rev_pct": mr.get("mainbz_rev_pct"),
            "corr_20d": mr.get("corr_20d"),
            "close": st.get("close"),
            "s_ret5": st.get("s_ret5"),
            "s_ret20": st.get("s_ret20"),
            "s_ret60": st.get("s_ret60"),
            "valuation_odds": st.get("valuation_odds"),
            "rhythm_code": st.get("rhythm_code"),
            "rhythm_label": st.get("rhythm_label"),
            "rhythm_tone": st.get("rhythm_tone"),
            "fwd5_ret": st.get("fwd5_ret"),
            "fwd20_ret": st.get("fwd20_ret"),
            "signals": pair_sigs,
        })

    # 选定对照股票（默认第 1 只核心龙头，前端可一键切换任意关联股）
    active_sc = stock_code.strip().upper() if stock_code else (scodes[0] if scodes else "")
    active_stock_info = next((s for s in stocks if s["ts_code"] == active_sc), stocks[0] if stocks else None)
    if active_stock_info:
        active_sc = active_stock_info["ts_code"]

    stock_series_map: dict[str, dict[str, Any]] = {}
    if active_sc and views.table_exists("v_company_trend"):
        start_d = str(trend[0]["trade_date"])
        end_d = str(trend[-1]["trade_date"])
        df_s = views.query(
            "SELECT trade_date, close_fwd FROM v_company_trend "
            "WHERE ts_code = ? AND trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
            [active_sc, start_d, end_d],
        )
        if not df_s.empty:
            df_s["s_ret20"] = df_s["close_fwd"] / df_s["close_fwd"].shift(20) - 1.0
            df_s["s_ret60"] = df_s["close_fwd"] / df_s["close_fwd"].shift(60) - 1.0
            if views.table_exists("v_empirical_stock_hist"):
                df_seh = views.query(
                    "SELECT trade_date, valuation_odds, rhythm_code FROM v_empirical_stock_hist "
                    "WHERE ts_code = ? AND trade_date >= ? AND trade_date <= ?",
                    [active_sc, start_d, end_d],
                )
                if not df_seh.empty:
                    df_s = df_s.merge(df_seh, on="trade_date", how="left")
            for r in views.records(df_s):
                stock_series_map[str(r["trade_date"])] = r

    # 对齐成同屏逐日序列（并实时计算逐日股期共振/逃顶信号，支持点击历史任意一天复盘！）
    aligned_series: list[dict[str, Any]] = []
    for f_row in trend:
        td = str(f_row["trade_date"])
        sr = stock_series_map.get(td)
        psigs = _evaluate_pair_signals(f_row, sr, signal_meta) if sr else []
        aligned_series.append({
            "trade_date": td,
            "px": f_row.get("px"),
            "ma20": f_row.get("ma20"),
            "ma60": f_row.get("ma60"),
            "ret5": f_row.get("ret5"),
            "ret10": f_row.get("ret10"),
            "ret20": f_row.get("ret20"),
            "ret60": f_row.get("ret60"),
            "pct_2y": f_row.get("pct_2y"),
            "ma_state": f_row.get("ma_state"),
            "fut_signal_code": f_row.get("fut_signal_code"),
            "fut_signal_label": f_row.get("fut_signal_label"),
            "fut_signal_tone": f_row.get("fut_signal_tone"),
            "wsr_vol": f_row.get("wsr_vol"),
            "wsr_unit": f_row.get("wsr_unit"),
            "wsr_pct_1y": f_row.get("wsr_pct_1y"),
            "wsr_chg20": f_row.get("wsr_chg20"),
            "wsr_cliff_20d": bool(f_row.get("wsr_cliff_20d")) if f_row.get("wsr_cliff_20d") is not None else False,
            "basis_pct": f_row.get("basis_pct"),
            "deliverable_inventory_state": f_row.get("deliverable_inventory_state"),
            "deliverable_inventory_label": f_row.get("deliverable_inventory_label"),
            "near_term_pricing_state": f_row.get("near_term_pricing_state"),
            "near_term_pricing_label": f_row.get("near_term_pricing_label"),
            "industry_inventory_state": f_row.get("industry_inventory_state") or "UNKNOWN",
            "industry_inventory_label": f_row.get("industry_inventory_label") or "未接入(未知)",
            "phys_code": f_row.get("phys_code"),
            "phys_label": f_row.get("phys_label"),
            "phys_tone": f_row.get("phys_tone"),
            "phys_summary": f_row.get("phys_summary"),
            "stock_close": sr.get("close_fwd") if sr else None,
            "stock_close_fwd": sr.get("close_fwd") if sr else None,
            "stock_ret20": sr.get("s_ret20") if sr else None,
            "stock_valuation": sr.get("valuation_odds") if sr else None,
            "stock_rhythm_code": sr.get("rhythm_code") if sr else None,
            "stock_rhythm_label": RHYTHM_META.get(str(sr.get("rhythm_code") or ""), {}).get("label") if sr else None,
            "pair_signals": [{"code": s["code"], "label": s["short_label"], "tone": s["tone"], "proof": s["proof"]} for s in psigs],
        })

    head_m = map_rows[0] if map_rows else {}
    return {
        "anchor_date": eff_date,
        "replay_asof": eff_date if is_replay else None,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "commodity": {
            "fut_code": code,
            "fut_name": str(latest_f.get("fut_name") or head_m.get("fut_name") or code),
            "fut_group": str(latest_f.get("fut_group") or head_m.get("fut_group") or ""),
            "unit": str(latest_f.get("unit") or head_m.get("unit") or ""),
            "impact_note": str(head_m.get("impact_note") or ""),
            "trade_date": str(latest_f.get("trade_date") or eff_date),
            "px": latest_f.get("px"),
            "ma20": latest_f.get("ma20"),
            "ma60": latest_f.get("ma60"),
            "ret5": latest_f.get("ret5"),
            "ret10": latest_f.get("ret10"),
            "ret20": latest_f.get("ret20"),
            "ret60": latest_f.get("ret60"),
            "pct_1y": latest_f.get("pct_1y"),
            "pct_2y": latest_f.get("pct_2y"),
            "ma_state": latest_f.get("ma_state"),
            "fut_signal_code": latest_f.get("fut_signal_code"),
            "fut_signal_label": latest_f.get("fut_signal_label"),
            "fut_signal_tone": latest_f.get("fut_signal_tone"),
            "wsr_vol": latest_f.get("wsr_vol"),
            "wsr_unit": str(latest_f.get("wsr_unit") or ""),
            "wsr_pct_1y": latest_f.get("wsr_pct_1y"),
            "wsr_chg20": latest_f.get("wsr_chg20"),
            "wsr_cliff_20d": bool(latest_f.get("wsr_cliff_20d")) if latest_f.get("wsr_cliff_20d") is not None else False,
            "basis_pct": latest_f.get("basis_pct"),
            "deliverable_inventory_state": str(latest_f.get("deliverable_inventory_state") or "NO_RECEIPT_DATA"),
            "deliverable_inventory_label": str(latest_f.get("deliverable_inventory_label") or "无交易所注册仓单"),
            "near_term_pricing_state": str(latest_f.get("near_term_pricing_state") or "ILLIQUID_OR_SAME"),
            "near_term_pricing_label": str(latest_f.get("near_term_pricing_label") or "同月或低流动未定"),
            "industry_inventory_state": str(latest_f.get("industry_inventory_state") or "UNKNOWN"),
            "industry_inventory_label": str(latest_f.get("industry_inventory_label") or "未接入(未知)"),
            "phys_code": str(latest_f.get("phys_code") or "NEUTRAL"),
            "phys_label": str(latest_f.get("phys_label") or "中性/分歧"),
            "phys_tone": str(latest_f.get("phys_tone") or "muted"),
            "phys_summary": str(latest_f.get("phys_summary") or ""),
            "signal_version": str(latest_f.get("signal_version") or COMMODITY_SIGNAL_VERSION),
        },
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "inventory_methodology": COMMODITY_INVENTORY_METHODOLOGY,
        "active_stock": active_stock_info,
        "stocks": stocks,
        "series": aligned_series,
        "signal_meta": signal_meta,
        "benchmark_disclaimer": dc.BENCHMARK_DISCLAIMER,
        "disclaimer": dc.DISCLAIMER,
        "percentile_hint": dc.PERCENTILE_HINT,
    }


def get_stock_linked_commodities(ts_code: str, anchor_date: str | None) -> list[dict[str, Any]]:
    """供个股详情页（CompanyDetail）反向联动：查询该股关联的商品期货风向标与共振/逃顶信号。"""
    if not views.table_exists("v_commodity_map") or not views.table_exists("v_commodity_trend"):
        return []
    df_m = views.query(
        "SELECT * FROM v_commodity_map WHERE ts_code = ? ORDER BY corr_20d DESC NULLS LAST, mainbz_rev_pct DESC NULLS LAST",
        [ts_code],
    )
    if df_m.empty:
        return []
    map_rows = views.records(df_m)
    fcodes = [str(r["fut_code"]) for r in map_rows]
    ph = ",".join("?" for _ in fcodes)
    eff = anchor_date or ""
    if eff:
        df_f = views.query(
            f"SELECT * FROM ("
            f"  SELECT *, row_number() OVER (PARTITION BY fut_code ORDER BY trade_date DESC) AS rn "
            f"  FROM v_commodity_trend WHERE fut_code IN ({ph}) AND trade_date <= ?"
            f") WHERE rn = 1",
            [*fcodes, eff],
        )
    else:
        df_f = views.query(
            f"SELECT * FROM ("
            f"  SELECT *, row_number() OVER (PARTITION BY fut_code ORDER BY trade_date DESC) AS rn "
            f"  FROM v_commodity_trend WHERE fut_code IN ({ph})"
            f") WHERE rn = 1",
            fcodes,
        )
    fut_by_code = {str(r["fut_code"]): r for r in views.records(df_f)}
    st_map = _fetch_stock_state_at_date([ts_code], eff or str(df_f["trade_date"].max()) if not df_f.empty else "")
    st = st_map.get(ts_code, {})

    signal_meta = get_commodity_signal_meta()
    out: list[dict[str, Any]] = []
    for mr in map_rows:
        fc = str(mr["fut_code"])
        f_row = fut_by_code.get(fc)
        if not f_row:
            continue
        pair_sigs = _evaluate_pair_signals(f_row, st, signal_meta)
        out.append({
            "fut_code": fc,
            "fut_name": str(mr["fut_name"]),
            "fut_group": str(mr["fut_group"]),
            "unit": str(mr.get("unit") or ""),
            "impact_note": str(mr.get("impact_note") or ""),
            "mainbz_product": str(mr.get("mainbz_product") or ""),
            "mainbz_rev_pct": mr.get("mainbz_rev_pct"),
            "corr_20d": mr.get("corr_20d"),
            "trade_date": str(f_row.get("trade_date") or ""),
            "px": f_row.get("px"),
            "ret5": f_row.get("ret5"),
            "ret20": f_row.get("ret20"),
            "ret60": f_row.get("ret60"),
            "pct_2y": f_row.get("pct_2y"),
            "above_ma20": bool(f_row.get("above_ma20")),
            "ma_state": str(f_row.get("ma_state") or ""),
            "fut_signal_code": str(f_row.get("fut_signal_code") or "NEUTRAL"),
            "fut_signal_label": str(f_row.get("fut_signal_label") or "常态震荡"),
            "fut_signal_tone": str(f_row.get("fut_signal_tone") or "muted"),
            "wsr_vol": f_row.get("wsr_vol"),
            "wsr_unit": str(f_row.get("wsr_unit") or ""),
            "wsr_pct_1y": f_row.get("wsr_pct_1y"),
            "basis_pct": f_row.get("basis_pct"),
            "deliverable_inventory_state": str(f_row.get("deliverable_inventory_state") or "NO_RECEIPT_DATA"),
            "deliverable_inventory_label": str(f_row.get("deliverable_inventory_label") or "无交易所注册仓单"),
            "near_term_pricing_state": str(f_row.get("near_term_pricing_state") or "ILLIQUID_OR_SAME"),
            "near_term_pricing_label": str(f_row.get("near_term_pricing_label") or "同月或低流动未定"),
            "industry_inventory_state": str(f_row.get("industry_inventory_state") or "UNKNOWN"),
            "industry_inventory_label": str(f_row.get("industry_inventory_label") or "未接入(未知)"),
            "phys_code": str(f_row.get("phys_code") or "NEUTRAL"),
            "phys_label": str(f_row.get("phys_label") or "中性/分歧"),
            "phys_tone": str(f_row.get("phys_tone") or "muted"),
            "phys_summary": str(f_row.get("phys_summary") or ""),
            "signal_version": str(f_row.get("signal_version") or COMMODITY_SIGNAL_VERSION),
            "signals": pair_sigs,
        })
    return out
