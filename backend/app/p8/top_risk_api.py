"""顶部风险雷达（top_risk_v1.0）只读查询模块，供 EmpiricalCard 零凌乱整合展示。"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..research.top_risk import (
    RISK_LEVEL_META,
    TOP_RISK_VERSION,
    get_rule_hash,
    load_top_risk_stats,
)
from . import views


def _fnum(v: Any) -> float | None:
    if v is None:
        return None
    try:
        x = float(v)
        return x if np.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _build_snapshot_dict(ts_code: str, trade_date: str, row: dict[str, Any] | None, stats_art: dict[str, Any]) -> dict[str, Any]:
    lv = str((row or {}).get("risk_level") or "NONE")
    meta = RISK_LEVEL_META.get(lv, RISK_LEVEL_META["NONE"])
    r_ver = str((row or {}).get("rule_version") or TOP_RISK_VERSION)
    r_hash = str((row or {}).get("rule_hash") or get_rule_hash())

    f1 = bool((row or {}).get("f1_bubble"))
    f2 = bool((row or {}).get("f2_volume_stagnation"))
    f3 = bool((row or {}).get("f3_industry_weakness"))
    f4 = bool((row or {}).get("f4_pit_fundamental_weakness"))

    bias120 = _fnum((row or {}).get("bias120"))
    val_odds = _fnum((row or {}).get("valuation_odds"))
    vol_r5 = _fnum((row or {}).get("vol_ratio5"))
    ret5 = _fnum((row or {}).get("ret5"))
    rel_ind = _fnum((row or {}).get("rel_ind_20d"))
    fin_bad = int((row or {}).get("pit_fin_bad_cnt") or 0)
    pit_ann = str((row or {}).get("ann_date") or "")
    l2_name = str((row or {}).get("l2_name") or "")

    reasons: list[str] = []
    if f1:
        reasons.append(
            f"F1泡沫过热(偏离MA120 {bias120*100:+.1f}%≥35% 且 逆向估值赔率 {val_odds:.0f}≤25即最贵25%)"
            if (bias120 is not None and val_odds is not None)
            else "F1泡沫过热"
        )
    if f2:
        reasons.append(
            f"F2高位放量滞涨(5日量比 {vol_r5:.2f}x · 5日 {ret5*100:+.1f}%)"
            if (vol_r5 is not None and ret5 is not None)
            else "F2高位放量滞涨"
        )
    if f3:
        reasons.append(
            f"F3跑输历史申万二级「{l2_name or '同业'}」(20日相对 {rel_ind*100:+.1f}%≤-8%)"
            if rel_ind is not None
            else "F3高位相对行业走弱"
        )
    if f4:
        reasons.append(
            f"F4高位+盘后隔离PIT财报转弱({fin_bad}项恶化 · 公告日 {pit_ann} < {trade_date})"
            if pit_ann
            else f"F4高位+PIT财报转弱({fin_bad}项)"
        )

    # 动态附带审计产物中的 60d/120d 样本外/全样本统计摘要（严禁手抄死常量）
    stats_note = ""
    if lv in ("YELLOW", "ORANGE", "RED"):
        fs_lv = (stats_art.get("full_summary") or {}).get(lv) or {}
        oos_lv = ((stats_art.get("is_vs_oos") or {}).get("OOS_2024_2026") or {}).get(lv) or {}
        if fs_lv.get("m60_n"):
            stats_note = (
                f"历史严格PIT实证(成熟N={fs_lv['m60_n']})：60d上涨率 {fs_lv['up60']}% / 中位 {fs_lv['med60']:+.1f}% "
                f"/ 深跌≥20%概率 {fs_lv['crash60_20']}%"
            )
            if oos_lv.get("m60_n"):
                stats_note += f" ｜ 24-26样本外(N={oos_lv['m60_n']})：60d中位 {oos_lv['med60']:+.1f}%"

    return {
        "trade_date": trade_date,
        "ts_code": ts_code,
        "rule_version": r_ver,
        "rule_hash": r_hash,
        "risk_level": lv,
        "risk_label": meta["label"],
        "short_label": meta["short_label"],
        "risk_tone": meta["tone"],
        "observation_tag": "前向观察 · 非强制清仓指令",
        "f1_bubble": f1,
        "f2_volume_stagnation": f2,
        "f3_industry_weakness": f3,
        "f4_pit_fundamental_weakness": f4,
        "triggers": reasons,
        "metrics": {
            "bias120": bias120,
            "valuation_odds": val_odds,
            "vol_ratio5": vol_r5,
            "rel_ind_20d": rel_ind,
            "pit_fin_bad_cnt": fin_bad,
            "pit_ann_date": pit_ann,
            "l2_name": l2_name,
        },
        "data_available_at": f"盘后隔离PIT（财报 ann_date < {trade_date} + 当日收盘量价）",
        "data_quality": str((row or {}).get("data_quality") or "PASS"),
        "position_guidance": meta["guidance"],
        "stats_note": stats_note,
    }


def get_top_risk_map(ts_code: str, trade_dates: list[str]) -> dict[str, dict[str, Any]]:
    """批量查询单只股票在指定日期集合上的顶部风险快照（支持最新日与历史点击回看）。"""
    if not trade_dates or not views.table_exists("v_top_risk_hist"):
        return {}
    code = ts_code.strip().upper()
    dates = sorted({str(d)[:10] for d in trade_dates if d})
    if not dates:
        return {}
    ph = ",".join("?" for _ in dates)
    df = views.query(
        f"SELECT * FROM v_top_risk_hist WHERE ts_code = ? AND trade_date IN ({ph})",
        [code, *dates],
    )
    by_dt = {str(r["trade_date"])[:10]: r for r in views.records(df)}
    stats_art = load_top_risk_stats()
    return {dt: _build_snapshot_dict(code, dt, by_dt.get(dt), stats_art) for dt in dates}
