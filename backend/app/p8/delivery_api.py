"""公司财务兑现度（FUNDAMENTAL_DELIVERY v1.0）只读 PIT 查询引擎。

核心原则：
1. 严格 PIT：仅可见 ``ann_date <= as_of_date`` 的财报；同业中位与分位同样严格仅统计
   ``l2_code = 当时历史申万二级 AND end_date = 同报告期 AND ann_date <= as_of_date`` 的已披露同业；
2. 透明分项、绝不硬凑虚假综合分：输出 6 项通用财务兑现维度，逐项展示公司值、同比/环比、
   历史同业中位、行业分位、有效样本数与缺失率；
3. 按公司商业模式分物种解读：研发期未盈利医药豁免利润增速并突出显示现金跑道；金融类豁免毛利/流动比；
   周期股提示联动观测关联期货与可交割仓单。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..research.fundamental_delivery import DELIVERY_VERSION
from . import views

ARCHETYPE_META: dict[str, dict[str, str]] = {
    "GENERAL": {
        "label": "通用成长/价值",
        "focus": "全面观察营收、单季扣非、毛利率、经营现金流、ROIC 与财务安全相对同业位置",
    },
    "CYCLICAL_COMMODITY": {
        "label": "大宗商品周期",
        "focus": "重点看毛利率拐点、单季扣非环比减亏/扭亏与负债安全；请联动对照上方商品期货与可交割仓单状态",
    },
    "RD_BIOTECH": {
        "label": "未盈利研发期医药",
        "focus": "研发期利润增速豁免考核，重点看账面现金储备、现金跑道（年数）、毛利率及营收商业化推进",
    },
    "FINANCIAL": {
        "label": "金融类",
        "focus": "金融业传统毛利率与流动比率不适用，已显式豁免；重点看营收、扣非盈利与资本回报",
    },
}

_PROFIT_STATE_LABEL = {
    "BOTH_POS": "正基数同比",
    "TURN_PROFIT": "扭亏为盈",
    "TURN_LOSS": "由盈转亏",
    "LOSS_NARROW": "亏损收窄",
    "LOSS_WIDEN": "亏损扩大",
    "NA": "缺少去年同期",
}

_QOQ_STATE_LABEL = {
    "BOTH_POS": "环比",
    "TURN_PROFIT": "环比扭亏",
    "TURN_LOSS": "环比转亏",
    "LOSS_NARROW": "环比减亏",
    "LOSS_WIDEN": "环比增亏",
    "NA": "",
}


def _fnum(v: Any) -> float | None:
    if v is None:
        return None
    try:
        x = float(v)
        return x if np.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _peer_stats(
    peers: pd.DataFrame,
    col: str,
    val: float | None,
    *,
    higher_is_better: bool = True,
    valid_mask: pd.Series | None = None,
) -> dict[str, Any]:
    total_n = int(len(peers))
    if total_n == 0 or col not in peers.columns:
        return {
            "peer_median": None,
            "peer_pct": None,
            "peer_valid_n": 0,
            "peer_total_n": total_n,
            "peer_missing_pct": 100.0 if total_n > 0 else None,
        }
    s = pd.to_numeric(peers[col], errors="coerce")
    if valid_mask is not None:
        s = s.where(valid_mask)
    s_valid = s.dropna()
    valid_n = int(len(s_valid))
    miss_pct = round((1.0 - valid_n / total_n) * 100.0, 1) if total_n > 0 else None
    if valid_n == 0:
        return {
            "peer_median": None,
            "peer_pct": None,
            "peer_valid_n": 0,
            "peer_total_n": total_n,
            "peer_missing_pct": miss_pct,
        }
    med = round(float(s_valid.median()), 2)
    pct = None
    if val is not None:
        if higher_is_better:
            pct = round(float((s_valid <= val).mean() * 100.0), 1)
        else:
            pct = round(float((s_valid >= val).mean() * 100.0), 1)
    return {
        "peer_median": med,
        "peer_pct": pct,
        "peer_valid_n": valid_n,
        "peer_total_n": total_n,
        "peer_missing_pct": miss_pct,
    }


def _fmt_pct(v: float | None, digits: int = 1, signed: bool = True) -> str:
    if v is None:
        return "–"
    return f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%"


def _fmt_yi(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v:+.2f}亿" if abs(v) < 100 else f"{v:+.1f}亿"


def _fmt_pp(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v:+.1f}pp"


def get_fundamental_delivery(ts_code: str, as_of_date: str | None = None) -> dict[str, Any] | None:
    """按 ``as_of_date`` 严格 PIT 计算单只股票的 6 项透明财务兑现度与历史同业对比。"""
    if not views.table_exists("v_fundamental_delivery"):
        return None

    code = ts_code.strip().upper()
    eff_date = (as_of_date or "").strip()[:10]
    if not eff_date:
        m = views.query("SELECT max(ann_date) AS d FROM v_fundamental_delivery")
        eff_date = str(m["d"].iloc[0]) if not m.empty and pd.notna(m["d"].iloc[0]) else "9999-12-31"

    # 1. 取截至 as_of_date 已披露的最近 4 个报告期（严格 ann_date <= eff_date）
    df_hist = views.query(
        "SELECT * FROM v_fundamental_delivery "
        "WHERE ts_code = ? AND ann_date <= ? "
        "ORDER BY end_date DESC, ann_date ASC LIMIT 4",
        [code, eff_date],
    )
    if df_hist.empty:
        return None

    hist_rows = views.records(df_hist)
    cur = hist_rows[0]
    end_date = str(cur.get("end_date") or "")
    ann_date = str(cur.get("ann_date") or "")
    l2_code = str(cur.get("l2_code") or "")
    l2_name = str(cur.get("l2_name") or "")
    l1_name = str(cur.get("l1_name") or "")
    archetype = str(cur.get("company_archetype") or "GENERAL")
    arch_info = ARCHETYPE_META.get(archetype, ARCHETYPE_META["GENERAL"])

    # 2. 严格 PIT 历史同业对比：仅取同一历史申万二级、同一报告期、且 ann_date <= eff_date 的已披露同业！
    peers = pd.DataFrame()
    if l2_code and end_date:
        peers = views.query(
            "SELECT ts_code, rev_yoy_pct, q_dedt_yoy_state, q_dedt_yoy_pct, "
            "grossprofit_margin, gm_yoy_pp, q_ocf_to_sales, ocf_to_dedt, "
            "roic, roic_yoy_pp, debt_to_assets, current_ratio "
            "FROM v_fundamental_delivery "
            "WHERE l2_code = ? AND end_date = ? AND ann_date <= ?",
            [l2_code, end_date, eff_date],
        )

    # 3. 逐项构建 6 个完全透明的分项兑现卡片（绝不硬凑综合 85 分）
    dims: list[dict[str, Any]] = []

    # ---- 维度 1：营收兑现 ----
    rev_yoy = _fnum(cur.get("rev_yoy_pct"))
    rev_basis = str(cur.get("rev_yoy_basis") or "单季同比")
    or_yoy = _fnum(cur.get("or_yoy"))
    rev_ps = _peer_stats(peers, "rev_yoy_pct", rev_yoy, higher_is_better=True)
    if rev_yoy is None:
        rev_status, rev_tone = "NA", "muted"
    elif rev_yoy >= 20.0 and (rev_ps["peer_pct"] is None or rev_ps["peer_pct"] >= 60.0):
        rev_status, rev_tone = "强兑现", "good"
    elif rev_yoy >= 5.0 and (rev_ps["peer_median"] is None or rev_yoy >= rev_ps["peer_median"]):
        rev_status, rev_tone = "跑赢同业", "good"
    elif rev_yoy >= 0.0:
        rev_status, rev_tone = "温和增长", "info"
    else:
        rev_status, rev_tone = "营收承压", "bad"
    dims.append({
        "key": "revenue",
        "title": f"营收增速（{rev_basis}）",
        "value": rev_yoy,
        "value_text": _fmt_pct(rev_yoy),
        "delta_text": f"累计同比 {_fmt_pct(or_yoy)}" if or_yoy is not None and rev_basis == "单季同比" else "",
        "peer_median_text": _fmt_pct(rev_ps["peer_median"]),
        "peer_pct": rev_ps["peer_pct"],
        "peer_valid_n": rev_ps["peer_valid_n"],
        "peer_total_n": rev_ps["peer_total_n"],
        "peer_missing_pct": rev_ps["peer_missing_pct"],
        "status": rev_status,
        "tone": rev_tone,
        "exempt": False,
    })

    # ---- 维度 2：扣非净利润（严格负基数与扭亏分类；RD_BIOTECH 豁免） ----
    q_dedt_yi = _fnum(cur.get("q_dedt_yi"))
    dedt_ttm_yi = _fnum(cur.get("dedt_ttm_yi"))
    yoy_state = str(cur.get("q_dedt_yoy_state") or "NA")
    yoy_pct = _fnum(cur.get("q_dedt_yoy_pct"))
    qoq_state = str(cur.get("q_dedt_qoq_state") or "NA")
    qoq_pct = _fnum(cur.get("q_dedt_qoq_pct"))

    # 仅在同业同样为正基数同比时计算同比分位，防负基数污染同业中位！
    pos_peer_mask = (peers["q_dedt_yoy_state"] == "BOTH_POS") if not peers.empty else None
    dedt_ps = _peer_stats(
        peers,
        "q_dedt_yoy_pct",
        yoy_pct if yoy_state == "BOTH_POS" else None,
        higher_is_better=True,
        valid_mask=pos_peer_mask,
    )

    if yoy_state == "BOTH_POS" and yoy_pct is not None:
        dedt_val_text = f"{_fmt_yi(q_dedt_yi)}（同比 {_fmt_pct(yoy_pct)}）"
    elif yoy_state == "LOSS_NARROW" and yoy_pct is not None:
        dedt_val_text = f"{_fmt_yi(q_dedt_yi)}（同比减亏 {yoy_pct:.1f}%）"
    elif yoy_state == "LOSS_WIDEN" and yoy_pct is not None:
        dedt_val_text = f"{_fmt_yi(q_dedt_yi)}（同比增亏 {abs(yoy_pct):.1f}%）"
    else:
        dedt_val_text = f"{_fmt_yi(q_dedt_yi)}（{_PROFIT_STATE_LABEL.get(yoy_state, yoy_state)}）"

    qoq_note = ""
    if qoq_state == "BOTH_POS" and qoq_pct is not None:
        qoq_note = f"单季环比 {_fmt_pct(qoq_pct)}"
    elif qoq_state == "LOSS_NARROW" and qoq_pct is not None:
        qoq_note = f"单季环比减亏 {qoq_pct:.1f}%"
    elif qoq_state == "LOSS_WIDEN" and qoq_pct is not None:
        qoq_note = f"单季环比增亏 {abs(qoq_pct):.1f}%"
    elif _QOQ_STATE_LABEL.get(qoq_state):
        qoq_note = _QOQ_STATE_LABEL[qoq_state]
    if dedt_ttm_yi is not None:
        qoq_note = f"{qoq_note} · TTM {_fmt_yi(dedt_ttm_yi)}".strip(" ·")

    if archetype == "RD_BIOTECH":
        dedt_status, dedt_tone, dedt_exempt = "研发期豁免", "info", True
    elif yoy_state == "TURN_PROFIT" or (yoy_state == "BOTH_POS" and yoy_pct is not None and yoy_pct >= 20.0):
        dedt_status, dedt_tone, dedt_exempt = "强兑现", "good", False
    elif yoy_state == "BOTH_POS" and yoy_pct is not None and yoy_pct >= 0.0:
        dedt_status, dedt_tone, dedt_exempt = "正增长", "good", False
    elif yoy_state == "LOSS_NARROW" or qoq_state in ("TURN_PROFIT", "LOSS_NARROW"):
        dedt_status, dedt_tone, dedt_exempt = "边际减亏", "warn", False
    elif yoy_state in ("TURN_LOSS", "LOSS_WIDEN") or (yoy_state == "BOTH_POS" and yoy_pct is not None and yoy_pct < -15.0):
        dedt_status, dedt_tone, dedt_exempt = "盈利承压", "bad", False
    else:
        dedt_status, dedt_tone, dedt_exempt = "小幅回落" if yoy_state == "BOTH_POS" else "观察", "muted", False

    dims.append({
        "key": "dedt_profit",
        "title": "单季扣非净利（含负基数/扭亏）",
        "value": yoy_pct if yoy_state == "BOTH_POS" else q_dedt_yi,
        "value_text": dedt_val_text,
        "delta_text": qoq_note,
        "peer_median_text": f"正基数同业中位 {_fmt_pct(dedt_ps['peer_median'])}" if dedt_ps["peer_median"] is not None else "–",
        "peer_pct": dedt_ps["peer_pct"] if not dedt_exempt else None,
        "peer_valid_n": dedt_ps["peer_valid_n"],
        "peer_total_n": dedt_ps["peer_total_n"],
        "peer_missing_pct": dedt_ps["peer_missing_pct"],
        "status": dedt_status,
        "tone": dedt_tone,
        "exempt": dedt_exempt,
    })

    # ---- 维度 3：毛利率与定价权（金融类豁免） ----
    gm = _fnum(cur.get("grossprofit_margin"))
    gm_yoy = _fnum(cur.get("gm_yoy_pp"))
    gm_qoq = _fnum(cur.get("gm_qoq_pp"))
    gm_ps = _peer_stats(peers, "grossprofit_margin", gm, higher_is_better=True)
    if archetype == "FINANCIAL":
        gm_status, gm_tone, gm_exempt = "金融口径豁免", "muted", True
    elif gm is None:
        gm_status, gm_tone, gm_exempt = "NA", "muted", False
    elif (gm_yoy is not None and gm_yoy >= 1.0) and (gm_ps["peer_pct"] is None or gm_ps["peer_pct"] >= 50.0):
        gm_status, gm_tone, gm_exempt = "毛利扩张", "good", False
    elif gm_ps["peer_pct"] is not None and gm_ps["peer_pct"] >= 70.0 and (gm_yoy is None or gm_yoy >= -1.5):
        gm_status, gm_tone, gm_exempt = "高毛利领先", "good", False
    elif gm_qoq is not None and gm_qoq >= 1.0 and gm < 10.0:
        gm_status, gm_tone, gm_exempt = "底部环比修复", "warn", False
    elif (gm_yoy is not None and gm_yoy <= -2.0) or gm <= 0:
        gm_status, gm_tone, gm_exempt = "毛利承压", "bad", False
    else:
        gm_status, gm_tone, gm_exempt = "毛利平稳", "info", False

    dims.append({
        "key": "gross_margin",
        "title": "毛利率与定价能力",
        "value": gm,
        "value_text": "金融豁免" if gm_exempt else _fmt_pct(gm, signed=False),
        "delta_text": "" if gm_exempt else f"同比 {_fmt_pp(gm_yoy)} · 环比 {_fmt_pp(gm_qoq)}",
        "peer_median_text": "–" if gm_exempt else _fmt_pct(gm_ps["peer_median"], signed=False),
        "peer_pct": None if gm_exempt else gm_ps["peer_pct"],
        "peer_valid_n": gm_ps["peer_valid_n"],
        "peer_total_n": gm_ps["peer_total_n"],
        "peer_missing_pct": gm_ps["peer_missing_pct"],
        "status": gm_status,
        "tone": gm_tone,
        "exempt": gm_exempt,
    })

    # ---- 维度 4：经营现金流与含金量 ----
    ocf_ttm_yi = _fnum(cur.get("ocf_ttm_yi"))
    q_ocf_yi = _fnum(cur.get("q_ocf_yi"))
    ocf_to_dedt = _fnum(cur.get("ocf_to_dedt"))
    q_ocf_sales = _fnum(cur.get("q_ocf_to_sales"))
    ocf_ps = _peer_stats(peers, "q_ocf_to_sales", q_ocf_sales, higher_is_better=True)
    if ocf_ttm_yi is not None and ocf_to_dedt is not None and ocf_to_dedt >= 0.85 and ocf_ttm_yi > 0:
        ocf_status, ocf_tone = "现金流扎实", "good"
    elif (ocf_ttm_yi is not None and ocf_ttm_yi > 0) or (q_ocf_yi is not None and q_ocf_yi > 0):
        ocf_status, ocf_tone = "经营净流入", "info"
    elif archetype == "RD_BIOTECH":
        ocf_status, ocf_tone = "研发净消耗", "warn"
    elif ocf_ttm_yi is None and q_ocf_yi is None:
        ocf_status, ocf_tone = "NA", "muted"
    else:
        ocf_status, ocf_tone = "现金流偏弱", "bad"

    ocf_val_text = f"TTM {_fmt_yi(ocf_ttm_yi)}" if ocf_ttm_yi is not None else f"单季 {_fmt_yi(q_ocf_yi)}"
    ocf_delta_parts = []
    if ocf_to_dedt is not None:
        ocf_delta_parts.append(f"净现比 {ocf_to_dedt:.2f}x")
    if q_ocf_sales is not None:
        ocf_delta_parts.append(f"单季收现率 {q_ocf_sales:.1f}%")
    dims.append({
        "key": "cashflow",
        "title": "经营现金流与盈利含金量",
        "value": ocf_ttm_yi if ocf_ttm_yi is not None else q_ocf_yi,
        "value_text": ocf_val_text,
        "delta_text": " · ".join(ocf_delta_parts),
        "peer_median_text": f"同业收现率 {_fmt_pct(ocf_ps['peer_median'], signed=False)}" if ocf_ps["peer_median"] is not None else "–",
        "peer_pct": ocf_ps["peer_pct"],
        "peer_valid_n": ocf_ps["peer_valid_n"],
        "peer_total_n": ocf_ps["peer_total_n"],
        "peer_missing_pct": ocf_ps["peer_missing_pct"],
        "status": ocf_status,
        "tone": ocf_tone,
        "exempt": False,
    })

    # ---- 维度 5：ROIC 投入资本回报 ----
    roic = _fnum(cur.get("roic"))
    roic_yoy = _fnum(cur.get("roic_yoy_pp"))
    roe_dt = _fnum(cur.get("roe_dt"))
    roic_ps = _peer_stats(peers, "roic", roic, higher_is_better=True)
    if archetype == "RD_BIOTECH":
        roic_status, roic_tone, roic_exempt = "研发期豁免", "info", True
    elif roic is None:
        roic_status, roic_tone, roic_exempt = "NA", "muted", False
    elif roic > 0 and (roic_ps["peer_pct"] is not None and roic_ps["peer_pct"] >= 70.0):
        roic_status, roic_tone, roic_exempt = "资本回报领先", "good", False
    elif roic > 0 and (roic_yoy is None or roic_yoy >= -1.0):
        roic_status, roic_tone, roic_exempt = "回报稳健", "info", False
    elif roic <= 0:
        roic_status, roic_tone, roic_exempt = "回报为负", "bad", False
    else:
        roic_status, roic_tone, roic_exempt = "回报下滑", "warn", False

    roic_delta = f"同比 {_fmt_pp(roic_yoy)}"
    if roe_dt is not None:
        roic_delta += f" · 扣非ROE {roe_dt:.1f}%"
    dims.append({
        "key": "roic",
        "title": "投入资本回报（当期 ROIC）",
        "value": roic,
        "value_text": _fmt_pct(roic, signed=False),
        "delta_text": roic_delta,
        "peer_median_text": _fmt_pct(roic_ps["peer_median"], signed=False),
        "peer_pct": None if roic_exempt else roic_ps["peer_pct"],
        "peer_valid_n": roic_ps["peer_valid_n"],
        "peer_total_n": roic_ps["peer_total_n"],
        "peer_missing_pct": roic_ps["peer_missing_pct"],
        "status": roic_status,
        "tone": roic_tone,
        "exempt": roic_exempt,
    })

    # ---- 维度 6：财务安全、现金储备与研发跑道 ----
    debt = _fnum(cur.get("debt_to_assets"))
    curr_r = _fnum(cur.get("current_ratio"))
    cash_yi = _fnum(cur.get("cash_bal_yi"))
    runway = _fnum(cur.get("cash_runway_years"))
    debt_ps = _peer_stats(peers, "debt_to_assets", debt, higher_is_better=False)

    if archetype == "RD_BIOTECH":
        if runway is not None:
            safe_val_text = f"现金 {cash_yi:.1f}亿 · 跑道 {runway:.1f}年" if cash_yi is not None else f"跑道 {runway:.1f}年"
            if runway >= 3.0:
                safe_status, safe_tone = "现金跑道充裕", "good"
            elif runway >= 1.5:
                safe_status, safe_tone = "跑道适中", "warn"
            else:
                safe_status, safe_tone = "警惕融资压力", "bad"
        else:
            safe_val_text = f"账面现金 {cash_yi:.1f}亿" if cash_yi is not None else _fmt_pct(debt, signed=False)
            safe_status, safe_tone = "现金储备稳健" if (debt is None or debt < 55) else "负债偏高", "info"
        safe_delta = f"资产负债率 {_fmt_pct(debt, signed=False)} · 流动比 {curr_r:.2f}" if curr_r is not None else f"资产负债率 {_fmt_pct(debt, signed=False)}"
    elif archetype == "FINANCIAL":
        safe_val_text = f"资产负债率 {_fmt_pct(debt, signed=False)}"
        safe_delta = "金融业高杠杆属经营常态"
        safe_status, safe_tone = "金融口径", "muted"
    else:
        safe_val_text = f"负债率 {_fmt_pct(debt, signed=False)}"
        if cash_yi is not None:
            safe_val_text += f" · 现金 {cash_yi:.1f}亿"
        parts = []
        if curr_r is not None:
            parts.append(f"流动比 {curr_r:.2f}")
        if runway is not None:
            parts.append(f"若按TTM净流出跑道 {runway:.1f}年")
        safe_delta = " · ".join(parts)
        if debt is None:
            safe_status, safe_tone = "NA", "muted"
        elif debt <= 50.0 and (curr_r is None or curr_r >= 1.2):
            safe_status, safe_tone = "财务稳健", "good"
        elif debt >= 70.0 and (curr_r is not None and curr_r < 1.1):
            safe_status, safe_tone = "高负债承压", "bad"
        elif debt >= 65.0:
            safe_status, safe_tone = "负债偏高", "warn"
        else:
            safe_status, safe_tone = "安全可控", "info"

    dims.append({
        "key": "safety",
        "title": "财务安全与现金储备" if archetype != "RD_BIOTECH" else "现金跑道与财务安全",
        "value": runway if (archetype == "RD_BIOTECH" and runway is not None) else debt,
        "value_text": safe_val_text,
        "delta_text": safe_delta,
        "peer_median_text": f"同业负债率中位 {_fmt_pct(debt_ps['peer_median'], signed=False)}" if debt_ps["peer_median"] is not None else "–",
        "peer_pct": None if archetype == "FINANCIAL" else debt_ps["peer_pct"],
        "peer_valid_n": debt_ps["peer_valid_n"],
        "peer_total_n": debt_ps["peer_total_n"],
        "peer_missing_pct": debt_ps["peer_missing_pct"],
        "status": safe_status,
        "tone": safe_tone,
        "exempt": archetype == "FINANCIAL",
    })

    # 4. 生成透明的定性综述（不给虚假精确总分，而是明确交代几项强/几项承压）
    active_dims = [d for d in dims if not d["exempt"] and d["status"] != "NA"]
    n_good = sum(1 for d in active_dims if d["tone"] == "good")
    n_bad = sum(1 for d in active_dims if d["tone"] == "bad")
    n_act = len(active_dims)

    if archetype == "RD_BIOTECH":
        delivery_label = f"研发期医药（{safe_status} · 营收{rev_status}）"
        delivery_tone = "good" if (safe_tone == "good" and rev_tone in ("good", "info")) else ("bad" if safe_tone == "bad" else "info")
    elif n_act == 0:
        delivery_label, delivery_tone = "有效财务维度不足", "muted"
    elif n_good >= 4 and n_bad == 0:
        delivery_label, delivery_tone = f"全面强兑现（{n_good}/{n_act} 项领跑或扩张）", "good"
    elif n_good >= 2 and n_bad <= 1:
        delivery_label, delivery_tone = f"良性兑现（{n_good} 项占优 / {n_bad} 项承压）", "good" if n_bad == 0 else "info"
    elif n_bad >= 3:
        delivery_label, delivery_tone = f"基本面承压（{n_bad}/{n_act} 项偏弱）", "bad"
    else:
        delivery_label, delivery_tone = f"分化/过渡期（{n_good} 项占优 / {n_bad} 项承压）", "warn" if n_bad >= 2 else "info"

    # 5. 近 4 季趋势简表（全部严格 ann_date <= eff_date）
    quarters = []
    for hr in hist_rows:
        st_y = str(hr.get("q_dedt_yoy_state") or "NA")
        yp = _fnum(hr.get("q_dedt_yoy_pct"))
        if st_y == "BOTH_POS" and yp is not None:
            prof_str = _fmt_pct(yp)
        elif st_y == "LOSS_NARROW" and yp is not None:
            prof_str = f"减亏{yp:.0f}%"
        elif st_y == "LOSS_WIDEN" and yp is not None:
            prof_str = f"增亏{abs(yp):.0f}%"
        else:
            prof_str = _PROFIT_STATE_LABEL.get(st_y, "–")
        quarters.append({
            "end_date": str(hr.get("end_date") or ""),
            "ann_date": str(hr.get("ann_date") or ""),
            "rev_yoy_pct": _fnum(hr.get("rev_yoy_pct")),
            "q_dedt_yi": _fnum(hr.get("q_dedt_yi")),
            "q_dedt_yoy_text": prof_str,
            "grossprofit_margin": _fnum(hr.get("grossprofit_margin")),
            "q_ocf_yi": _fnum(hr.get("q_ocf_yi")),
            "roic": _fnum(hr.get("roic")),
            "debt_to_assets": _fnum(hr.get("debt_to_assets")),
        })

    return {
        "version": DELIVERY_VERSION,
        "ts_code": code,
        "as_of_date": eff_date,
        "report_end_date": end_date,
        "ann_date": ann_date,
        "pit_note": (
            f"严格PIT：仅使用截至 {eff_date} 已公开披露的首次财报（本报告期 {end_date}，实际公告日 {ann_date}），"
            f"同业中位仅统计当时已归属申万二级「{l2_name or '未分类'}」且已披露同报告期的 {int(len(peers))} 家公司。"
            "本模块仅衡量财务兑现度，不替代临床进展、订单或全行业库存等非财报产业验证。"
        ),
        "peer_industry_l1": l1_name,
        "peer_industry_l2": l2_name,
        "peer_sample_n": int(len(peers)),
        "company_archetype": archetype,
        "archetype_label": arch_info["label"],
        "archetype_focus": arch_info["focus"],
        "delivery_label": delivery_label,
        "delivery_tone": delivery_tone,
        "dimensions": dims,
        "quarters": quarters,
    }
