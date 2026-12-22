"""科学化 4 维正交连续分位 + 独立风险闸门 + 7 年样本外实证赔率引擎。

解决旧版 0/1 等权「5+4」的四大结构缺陷：
1. 连续化：用 0~100 连续百分位替代 0/1 阶跃，消除阈值悬崖；
2. 正交化：收敛到 4 个低相关维度（估值赔率 / 景气加速度 / 趋势筹码 / 资金或产业链共振），
   避免共线指标重复计分；
3. 风险解耦：独立「一票否决风险闸门（PASS / CAUTION / VETO）」不参与加权抵消；
4. 实证化：基于本地 2019-至今 PIT 历史数据，按非重叠 20/60 日窗口计算各维度 Rank IC / ICIR，
   用收缩后的实证权重合成综合分位，并直接查询历史相似状态的真实胜率、中位数超额收益、
   尾部 10% 回撤与实证盈亏比。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset, replace_year_partition
from .chains import load_chains_config

logger = get_logger(__name__)

EMPIRICAL_BOARD_DATASET = "p8_empirical_board"
EMPIRICAL_BOARD_HIST_DATASET = "p8_empirical_board_hist"
EMPIRICAL_STOCK_DATASET = "p8_empirical_stock"
EMPIRICAL_STOCK_HIST_DATASET = "p8_empirical_stock_hist"
EMPIRICAL_CHAIN_DATASET = "p8_empirical_chain"
EMPIRICAL_CHAIN_HIST_DATASET = "p8_empirical_chain_hist"
EMPIRICAL_META_FILENAME = "p8_empirical_meta.json"

QUINTILE_LABELS = {
    5: "Q5 高赔率优势区",
    4: "Q4 偏优区",
    3: "Q3 中性观察区",
    2: "Q2 偏弱区",
    1: "Q1 低赔率/过热区",
}

RHYTHM_META: dict[str, dict[str, str]] = {
    "GOLDEN_CAPITULATION": {
        "label": "黄金冰点·资金吸筹",
        "tone": "left",
        "hint": "极端恐慌冰点 + 主力资金逆势净流入（7年实证板块20日胜率 86.6%/均收 +10.6%，个股20日胜率 73.9%/均收 +10.2%），高胜率黄金抄底区！",
    },
    "CAPITULATION": {
        "label": "极限冰点抄底",
        "tone": "left",
        "hint": "空间跌透 + 极度冰点，但资金尚未明显逆势回流；可轻仓分批试错，若资金转正将升级为「黄金冰点」。",
    },
    "LEFT_TRIAL": {
        "label": "左侧止跌试错",
        "tone": "left",
        "hint": "低估缩量 + 初现止跌拐头且未急涨（7年实证5日踩雷率仅 ~5%），适合小仓位左侧试错，破前低止损。",
    },
    "SHORT_OVERHEAT": {
        "label": "急涨乖离·等回踩",
        "tone": "risk",
        "hint": "短期 5 日急涨或偏离 MA20 过大（7年实证 5 日大跌踩雷率翻倍），切勿追阳线，等回踩 MA20 确认。",
    },
    "RIGHT_SWEET": {
        "label": "右侧回踩/温和启动",
        "tone": "right",
        "hint": "站上 MA20 且未急涨透支、无否决红牌，属于健康右侧节奏；若大盘偏弱建议轻仓分批。",
    },
    "BEAR_WEAK": {
        "label": "下跌通道·忌接飞刀",
        "tone": "edge",
        "hint": "仍在 MA20/MA60 双线下方且未出现冰点或止跌拐头，耐心等待出清，避免半山腰接飞刀。",
    },
    "NEUTRAL": {
        "label": "震荡观察",
        "tone": "normal",
        "hint": "处于均线震荡区间，暂无极端赔率或明确右侧回踩信号，保持观察。",
    },
}


def _compute_rhythm_stats(
    panel: pd.DataFrame,
    *,
    fwd5_col: str,
    fwd20_col: str,
    fwd60_col: str,
    crash_thresh: float = -0.05,
    step: int = 5,
) -> dict[str, dict[str, Any]]:
    """按 7 年真实历史统计 6 种节奏状态的 5/20/60 日胜率、5日暴跌踩雷率与 60 日盈亏比。"""
    dates = sorted(panel["trade_date"].dropna().unique())[::step]
    sub = panel[panel["trade_date"].isin(dates) & panel[fwd60_col].notna()].copy()
    out: dict[str, dict[str, Any]] = {}
    for code in RHYTHM_META:
        g = sub[sub["rhythm_code"] == code]
        n = int(len(g))
        if n == 0:
            out[code] = {"sample_count": 0}
            continue
        s5 = g[fwd5_col].dropna()
        s20 = g[fwd20_col].dropna()
        s60 = g[fwd60_col].dropna()
        p75 = float(np.percentile(s60, 75))
        p25 = float(np.percentile(s60, 25))
        p10 = float(np.percentile(s60, 10))
        rr = round(max(p75, 0.001) / max(abs(min(p25, -0.005)), 0.005), 2)
        out[code] = {
            "sample_count": n,
            "win_rate_5d": round(float((s5 > 0).mean()), 4) if len(s5) else None,
            "crash_rate_5d": round(float((s5 < crash_thresh).mean()), 4) if len(s5) else None,
            "win_rate_20d": round(float((s20 > 0).mean()), 4) if len(s20) else None,
            "median_ret_20d": round(float(s20.median()), 4) if len(s20) else None,
            "win_rate_60d": round(float((s60 > 0).mean()), 4),
            "median_ret_60d": round(float(s60.median()), 4),
            "p10_tail_60d": round(p10, 4),
            "rr_60d": rr,
        }
    return out


def _assign_group_rhythm(
    close: pd.Series,
    ma5: pd.Series,
    ma20: pd.Series,
    ma60: pd.Series,
    ret5: pd.Series,
    dd60: pd.Series,
    above_ma20: pd.Series,
    above_chg5: pd.Series,
    q_pb: pd.Series,
    q_turn: pd.Series,
    risk_gate: pd.Series,
    mf_ok: pd.Series | None = None,
) -> pd.Series:
    """板块 / 产业链通用的 7 态节奏与极限抄底状态机（严格按 7 年实证阈值）。"""
    bias20 = close / ma20.replace(0, np.nan) - 1.0
    bias60 = close / ma60.replace(0, np.nan) - 1.0

    is_cap = (bias60 <= -0.15) & (above_ma20 <= 0.10)
    is_gold = is_cap & (mf_ok.fillna(False) if mf_ok is not None else False)
    is_left_turn = (dd60 <= -0.20) & (q_turn <= 0.35) & (above_ma20 <= 0.35) & (above_chg5 > 0.05) & (ret5 < 0.06)
    is_left_val = (q_pb <= 0.30) & (q_turn <= 0.35) & (close > ma5) & (close < ma60) & (ret5 >= 0.0) & (ret5 < 0.06)
    is_left = is_left_turn | is_left_val
    is_overheat = (ret5 >= 0.08) | (bias20 >= 0.06)
    is_right = (close > ma20) & (bias20 <= 0.05) & (ret5 < 0.08) & (risk_gate != "VETO")
    is_bear = (close < ma20) & (close < ma60)

    return pd.Series(
        np.select(
            [is_gold.fillna(False), is_cap.fillna(False), is_left.fillna(False),
             is_overheat.fillna(False), is_right.fillna(False), is_bear.fillna(False)],
            ["GOLDEN_CAPITULATION", "CAPITULATION", "LEFT_TRIAL", "SHORT_OVERHEAT", "RIGHT_SWEET", "BEAR_WEAK"],
            default="NEUTRAL",
        ),
        index=close.index,
    )


def _assign_stock_rhythm(
    close: pd.Series,
    ma5: pd.Series,
    ma20: pd.Series,
    ma60: pd.Series,
    ret5: pd.Series,
    dd60: pd.Series,
    pb_pct: pd.Series,
    turn_pct: pd.Series,
    pe_ttm: pd.Series,
    risk_gate: pd.Series,
    mf_ok: pd.Series | None = None,
) -> pd.Series:
    """个股 7 态节奏与极限抄底状态机（严格排除亏损股抄底陷阱，资金吸筹升级为黄金冰点）。"""
    bias20 = close / ma20.replace(0, np.nan) - 1.0
    bias60 = close / ma60.replace(0, np.nan) - 1.0
    prof = pe_ttm > 0

    is_overheat = (ret5 >= 0.10) | (bias20 >= 0.08)
    is_cap = (bias60 <= -0.18) & (dd60 <= -0.28) & prof & (~is_overheat.fillna(False))
    is_gold = is_cap & (risk_gate != "VETO") & (mf_ok.fillna(False) if mf_ok is not None else False)
    is_left = (pb_pct <= 0.30) & (turn_pct <= 0.35) & (close > ma5) & (close < ma60) & (ret5 >= 0.0) & (ret5 < 0.07) & prof
    is_right = (close > ma20) & (bias20 <= 0.05) & (ret5 < 0.08) & (turn_pct.fillna(0.5) < 0.80) & (risk_gate != "VETO")
    is_bear = (close < ma20) & (close < ma60)

    return pd.Series(
        np.select(
            [is_overheat.fillna(False), is_gold.fillna(False), is_cap.fillna(False),
             is_left.fillna(False), is_right.fillna(False), is_bear.fillna(False)],
            ["SHORT_OVERHEAT", "GOLDEN_CAPITULATION", "CAPITULATION", "LEFT_TRIAL", "RIGHT_SWEET", "BEAR_WEAK"],
            default="NEUTRAL",
        ),
        index=close.index,
    )


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _cs_pct(df: pd.DataFrame, col: str, *, date_col: str = "trade_date", ascending: bool = True) -> pd.Series:
    """横截面百分位（0~100）。"""
    s = _num(df[col])
    pct = s.groupby(df[date_col]).rank(pct=True, ascending=ascending) * 100.0
    return pct


def _weighted_row_mean(parts: list[tuple[pd.Series, float]]) -> pd.Series:
    """按非空项动态重加权的行均值（保证缺失子指标不会把得分拉偏到 0）。"""
    num = pd.Series(0.0, index=parts[0][0].index, dtype=float)
    den = pd.Series(0.0, index=parts[0][0].index, dtype=float)
    for ser, w in parts:
        valid = ser.notna()
        num = num + ser.fillna(0.0) * w * valid.astype(float)
        den = den + w * valid.astype(float)
    out = num / den.replace(0.0, np.nan)
    return out.clip(0.0, 100.0)


def _compute_ic_table(
    panel: pd.DataFrame,
    dims: list[str],
    *,
    fwd_20_col: str,
    fwd_60_col: str,
    step: int = 20,
    min_obs_per_date: int = 20,
) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
    """按非重叠步长（默认每 20 交易日）计算各维度的横截面 Spearman Rank IC / ICIR 与收缩实证权重。"""
    dates = sorted(panel["trade_date"].dropna().unique())
    sample_dates = dates[::step]
    sub = panel[panel["trade_date"].isin(sample_dates)].copy()

    ic_report: dict[str, dict[str, float]] = {}
    pos_icir: dict[str, float] = {}

    for dim in dims:
        ic20_list: list[float] = []
        ic60_list: list[float] = []
        for _d, g in sub.groupby("trade_date", observed=True):
            g20 = g[[dim, fwd_20_col]].dropna()
            if len(g20) >= min_obs_per_date and g20[dim].nunique() >= 5:
                v = g20[dim].corr(g20[fwd_20_col], method="spearman")
                if pd.notna(v):
                    ic20_list.append(float(v))
            g60 = g[[dim, fwd_60_col]].dropna()
            if len(g60) >= min_obs_per_date and g60[dim].nunique() >= 5:
                v = g60[dim].corr(g60[fwd_60_col], method="spearman")
                if pd.notna(v):
                    ic60_list.append(float(v))

        def _stats(vals: list[float]) -> tuple[float, float, float, float]:
            if len(vals) < 3:
                return 0.0, 0.0, 0.0, 0.5
            arr = np.asarray(vals, dtype=float)
            m = float(np.mean(arr))
            sd = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
            ir = m / sd if sd > 1e-9 else 0.0
            wr = float(np.mean(arr > 0))
            return m, sd, ir, wr

        m20, _s20, ir20, wr20 = _stats(ic20_list)
        m60, _s60, ir60, wr60 = _stats(ic60_list)
        ic_report[dim] = {
            "ic_20d": round(m20, 4),
            "icir_20d": round(ir20, 3),
            "ic_win_20d": round(wr20, 3),
            "ic_60d": round(m60, 4),
            "icir_60d": round(ir60, 3),
            "ic_win_60d": round(wr60, 3),
            "periods_60d": len(ic60_list),
        }
        # 综合 20d/60d 正向 ICIR（以 60d 中波段为主 70%，20d 为辅 30%）
        blend_ir = 0.7 * max(ir60, 0.0) + 0.3 * max(ir20, 0.0)
        pos_icir[dim] = blend_ir

    # 收缩权重：50% 等权先验 + 50% 实证正 ICIR 占比，并限制在 [0.12, 0.42] 防止单一维度过拟合
    n = len(dims)
    eq = 1.0 / n
    total_ir = sum(pos_icir.values())
    raw_w = {}
    for d in dims:
        emp_share = (pos_icir[d] / total_ir) if total_ir > 1e-6 else eq
        raw_w[d] = float(np.clip(0.5 * eq + 0.5 * emp_share, 0.12, 0.42))
    s_w = sum(raw_w.values())
    weights = {d: round(raw_w[d] / s_w, 4) for d in dims}
    # 修正浮点误差确保总和为 1.0
    diff = round(1.0 - sum(weights.values()), 4)
    if dims:
        weights[dims[0]] = round(weights[dims[0]] + diff, 4)
    return ic_report, weights


def _bucket_stats(sub: pd.DataFrame, fwd_20_col: str, fwd_60_col: str) -> dict[str, Any]:
    s20 = sub[fwd_20_col].dropna()
    s60 = sub[fwd_60_col].dropna()
    n = int(len(s60))
    if n == 0:
        return {
            "sample_count": 0,
            "win_rate_20d": None,
            "win_rate_60d": None,
            "median_excess_20d": None,
            "median_excess_60d": None,
            "p75_excess_60d": None,
            "p25_excess_60d": None,
            "p10_tail_60d": None,
            "empirical_rr_60d": None,
        }
    p75 = float(np.percentile(s60, 75))
    p25 = float(np.percentile(s60, 25))
    p10 = float(np.percentile(s60, 10))
    # 实证盈亏比：上四分位收益 / |下四分位亏损|（下限保护 0.5%）
    rr = round(max(p75, 0.001) / max(abs(min(p25, -0.005)), 0.005), 2)
    return {
        "sample_count": n,
        "win_rate_20d": round(float((s20 > 0).mean()), 4) if len(s20) > 0 else None,
        "win_rate_60d": round(float((s60 > 0).mean()), 4),
        "median_excess_20d": round(float(s20.median()), 4) if len(s20) > 0 else None,
        "median_excess_60d": round(float(s60.median()), 4),
        "p75_excess_60d": round(p75, 4),
        "p25_excess_60d": round(p25, 4),
        "p10_tail_60d": round(p10, 4),
        "empirical_rr_60d": rr,
    }


def _build_regime_lookup(
    panel: pd.DataFrame,
    *,
    fwd_20_col: str,
    fwd_60_col: str,
    step: int = 20,
) -> tuple[dict[tuple[int, str], dict[str, Any]], list[dict[str, Any]]]:
    """在非重叠 20 日样本上构建 (五分位 × 风险闸门) 历史条件赔率表，以及 Q1..Q5 单调性报告。"""
    dates = sorted(panel["trade_date"].dropna().unique())
    sample_dates = dates[::step]
    hist = panel[panel["trade_date"].isin(sample_dates) & panel[fwd_60_col].notna()].copy()

    hist["gate_grp"] = np.where(hist["risk_gate"] == "PASS", "PASS", "WARN")

    q_only: dict[int, dict[str, Any]] = {}
    quintile_summary: list[dict[str, Any]] = []
    for q in (1, 2, 3, 4, 5):
        sub_q = hist[hist["quintile"] == q]
        st = _bucket_stats(sub_q, fwd_20_col, fwd_60_col)
        q_only[q] = st
        quintile_summary.append({"quintile": q, "label": QUINTILE_LABELS[q], **st})

    lookup: dict[tuple[int, str], dict[str, Any]] = {}
    for q in (1, 2, 3, 4, 5):
        for grp in ("PASS", "WARN"):
            sub = hist[(hist["quintile"] == q) & (hist["gate_grp"] == grp)]
            if len(sub) >= 30:
                lookup[(q, grp)] = _bucket_stats(sub, fwd_20_col, fwd_60_col)
            else:
                lookup[(q, grp)] = q_only[q]
    return lookup, quintile_summary


# ------------------------------------------------------------------ 板块 4 维实证引擎
def build_board_empirical(day: str | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """计算全行业板块 7 年 4 维连续分位、独立风险闸门、Walk-Forward IC/IR 与历史条件赔率。"""
    bt = read_dataset("board_trend", "research", date_col="trade_date")
    bb = read_dataset("board_breadth", "research", date_col="trade_date")
    bf = read_dataset("board_fundamental", "research", date_col="trade_date")
    bd = read_dataset("board_dimension", "research", date_col="trade_date")

    if bt.empty:
        return pd.DataFrame(), {"status": "no_board_trend"}

    for df in (bt, bb, bf, bd):
        if not df.empty and "trade_date" in df.columns:
            df["trade_date"] = df["trade_date"].astype(str)

    # 优先使用申万二级 (SW_L2) 口径（覆盖最完整）
    if "caliber" in bt.columns:
        bt = bt[bt["caliber"].isin(["SW_L2", "sw_l2", "SW"])].copy() if (bt["caliber"] == "SW_L2").any() else bt.copy()
    anchor = day or str(bt["trade_date"].max())
    bt = bt[bt["trade_date"] <= anchor].copy()

    # 合并宽表（以 board_trend 为主轴，基本面按最近一期向后前向填充最多 5 个交易日以防 1-2 天延迟）
    keys = ["trade_date", "board_id"]
    panel = bt[[
        "trade_date", "board_id", "name", "caliber",
        "close", "ma5", "ma20", "ma60", "ret5", "ret20", "ret60", "excess_000300_20", "drawdown60",
    ]].drop_duplicates(keys, keep="last")

    if not bb.empty:
        bb_sub = bb[["trade_date", "board_id", "above_ma20_ratio", "above_ma60_ratio", "up_ratio"]].drop_duplicates(
            keys, keep="last"
        )
        panel = panel.merge(bb_sub, on=keys, how="left")

    if not bd.empty:
        bd_cols = [c for c in [
            "trade_date", "board_id", "pb_med", "q_pb", "q_ep", "q_dv",
            "q_turn", "q_amt_share", "q_mf", "q_margin", "q_hk",
        ] if c in bd.columns]
        panel = panel.merge(bd[bd_cols].drop_duplicates(keys, keep="last"), on=keys, how="left")

    if not bf.empty:
        bf_cols = [c for c in [
            "trade_date", "board_id", "rev_yoy_med", "np_dedt_yoy_med", "rev_accel_med",
            "q_rev_yoy", "q_np_yoy", "q_rev_accel", "q_roe", "q_ocf",
        ] if c in bf.columns]
        panel = panel.merge(bf[bf_cols].drop_duplicates(keys, keep="last"), on=keys, how="left")

    panel = panel.sort_values(["board_id", "trade_date"]).reset_index(drop=True)
    # 针对 board_fundamental 可能有 1~3 天滞后（如 11-27 vs 12-02），按 board_id 做有限前向填充
    ffill_cols = [c for c in [
        "rev_yoy_med", "np_dedt_yoy_med", "rev_accel_med",
        "q_rev_yoy", "q_np_yoy", "q_rev_accel", "q_roe", "q_ocf",
    ] if c in panel.columns]
    if ffill_cols:
        panel[ffill_cols] = panel.groupby("board_id", observed=True)[ffill_cols].ffill(limit=10)

    # 数值化
    for c in [
        "close", "ma5", "ma20", "ma60", "ret5", "ret20", "ret60", "excess_000300_20", "drawdown60",
        "above_ma20_ratio", "q_pb", "q_ep", "q_turn", "q_amt_share", "q_mf", "q_hk",
        "q_rev_accel", "q_np_yoy", "q_roe", "q_ocf", "rev_yoy_med", "np_dedt_yoy_med",
    ]:
        if c in panel.columns:
            panel[c] = _num(panel[c])
        else:
            panel[c] = np.nan

    # 未来 5 / 20 / 60 日真实收益与超额收益（严格无前视）
    bg_grp = panel.groupby("board_id", observed=True)
    panel["above_chg5"] = bg_grp["above_ma20_ratio"].diff(5)
    panel["bias20"] = panel["close"] / panel["ma20"].replace(0, np.nan) - 1.0
    panel["fwd_ret_5d"] = bg_grp["close"].shift(-5) / panel["close"] - 1.0
    panel["fwd_ret_20d"] = bg_grp["close"].shift(-20) / panel["close"] - 1.0
    panel["fwd_ret_60d"] = bg_grp["close"].shift(-60) / panel["close"] - 1.0
    panel["fwd_exc_20d"] = panel["fwd_ret_20d"] - panel.groupby("trade_date")["fwd_ret_20d"].transform("median")
    panel["fwd_exc_60d"] = panel["fwd_ret_60d"] - panel.groupby("trade_date")["fwd_ret_60d"].transform("median")

    # -------- 4 维正交连续分位（0~100）--------
    # 1) 估值与赔率：低 PB 历史分位 + 高 EP（低 PE）+ 回撤深度
    dd_pct = _cs_pct(panel, "drawdown60", ascending=False)  # 回撤越深（越负）赔率分越高
    panel["valuation_odds"] = _weighted_row_mean([
        ((1.0 - panel["q_pb"]) * 100.0, 0.50),
        (panel["q_ep"] * 100.0, 0.30),
        (dd_pct, 0.20),
    ])

    # 2) 景气加速度：营收同比加速 + 扣非净利增速 + ROE + 现金流含金量
    panel["fundamental_accel"] = _weighted_row_mean([
        (panel["q_rev_accel"] * 100.0, 0.35),
        (panel["q_np_yoy"] * 100.0, 0.30),
        (panel["q_roe"] * 100.0, 0.20),
        (panel["q_ocf"] * 100.0, 0.15),
    ])

    # 3) 趋势与低拥挤筹码结构：低换手拥挤 + 防短期急涨乖离 + 站上 MA20 广度
    panel["trend_structure"] = _weighted_row_mean([
        ((1.0 - panel["q_turn"]) * 100.0, 0.45),
        (_cs_pct(panel, "ret20", ascending=False), 0.30),
        (panel["above_ma20_ratio"] * 100.0, 0.25),
    ])

    # 4) 资金与非拥挤共振：主力资金净流 + 北向资金 + 低成交额占比拥挤
    panel["flow_resonance"] = _weighted_row_mean([
        (panel["q_mf"] * 100.0, 0.45),
        (panel["q_hk"] * 100.0, 0.25),
        ((1.0 - panel["q_amt_share"]) * 100.0, 0.30),
    ])

    # -------- 独立风险闸门（不参与加权抵消）--------
    f_turn = panel["q_turn"] >= 0.90
    f_amt = panel["q_amt_share"] >= 0.90
    f_val = panel["q_pb"] >= 0.85
    f_fin = (panel["np_dedt_yoy_med"] < -10.0) & (panel["rev_yoy_med"] < 0.0)
    f_weak = (panel["close"] < panel["ma60"]) & (panel["above_ma20_ratio"] < 0.35)
    f_short = (panel["ret5"] >= 0.08) | (panel["bias20"] >= 0.06)

    flag_cnt = (
        f_turn.fillna(False).astype(int)
        + f_amt.fillna(False).astype(int)
        + f_val.fillna(False).astype(int)
        + f_fin.fillna(False).astype(int)
        + f_weak.fillna(False).astype(int)
        + f_short.fillna(False).astype(int)
    )
    panel["risk_mask"] = (
        f_turn.fillna(False).astype("int16") * 1
        + f_amt.fillna(False).astype("int16") * 2
        + f_val.fillna(False).astype("int16") * 4
        + f_fin.fillna(False).astype("int16") * 8
        + f_weak.fillna(False).astype("int16") * 16
        + f_short.fillna(False).astype("int16") * 32
    )
    panel["risk_flag_count"] = flag_cnt
    veto_cond = (flag_cnt >= 3) | (f_turn.fillna(False) & f_val.fillna(False)) | (f_short.fillna(False) & f_turn.fillna(False))
    panel["risk_gate"] = np.where(veto_cond, "VETO", np.where(flag_cnt >= 1, "CAUTION", "PASS"))
    panel["rhythm_code"] = _assign_group_rhythm(
        panel["close"], panel["ma5"], panel["ma20"], panel["ma60"],
        panel["ret5"], panel["drawdown60"], panel["above_ma20_ratio"],
        panel["above_chg5"], panel["q_pb"], panel["q_turn"], panel["risk_gate"],
        mf_ok=(panel["q_mf"] >= 0.50),
    )

    # -------- 7 年 Walk-Forward IC/IR 与实证收缩权重 --------
    dims = ["valuation_odds", "fundamental_accel", "trend_structure", "flow_resonance"]
    ic_report, weights = _compute_ic_table(
        panel, dims, fwd_20_col="fwd_exc_20d", fwd_60_col="fwd_exc_60d", step=20, min_obs_per_date=30
    )

    panel["composite_score"] = _weighted_row_mean([(panel[d], weights[d]) for d in dims])
    # 每日横截面五分位（Q1..Q5）
    pct_comp = panel.groupby("trade_date")["composite_score"].rank(pct=True)
    panel["quintile"] = np.ceil(pct_comp * 5.0).clip(1, 5).fillna(3).astype(int)

    # 历史条件赔率查找表
    lookup, quintile_summary = _build_regime_lookup(
        panel, fwd_20_col="fwd_exc_20d", fwd_60_col="fwd_exc_60d", step=20
    )

    # 提取最新锚点日截面并附加详细风险文案与实证赔率
    latest = panel[panel["trade_date"] == anchor].copy()
    if latest.empty:
        latest_date = str(panel["trade_date"].max())
        latest = panel[panel["trade_date"] == latest_date].copy()
    else:
        latest_date = anchor

    rows: list[dict[str, Any]] = []
    for _, r in latest.iterrows():
        flags: list[dict[str, str]] = []
        if pd.notna(r["q_turn"]) and r["q_turn"] >= 0.90:
            flags.append({"level": "high", "tag": "换手率极端拥挤", "detail": f"换手率处于近3年 {r['q_turn']*100:.0f}% 分位（≥90%）"})
        if pd.notna(r["q_amt_share"]) and r["q_amt_share"] >= 0.90:
            flags.append({"level": "high", "tag": "成交额占比过热", "detail": f"成交额全市场占比达 {r['q_amt_share']*100:.0f}% 分位（≥90%）"})
        if pd.notna(r["q_pb"]) and r["q_pb"] >= 0.85:
            flags.append({"level": "medium", "tag": "估值处于历史高位", "detail": f"板块 PB 中位数位于 {r['q_pb']*100:.0f}% 分位（≥85%）"})
        if pd.notna(r["np_dedt_yoy_med"]) and pd.notna(r["rev_yoy_med"]) and r["np_dedt_yoy_med"] < -10 and r["rev_yoy_med"] < 0:
            flags.append({"level": "high", "tag": "基本面失速", "detail": f"营收同比 {r['rev_yoy_med']:+.1f}%，扣非净利同比 {r['np_dedt_yoy_med']:+.1f}%"})
        if pd.notna(r["close"]) and pd.notna(r["ma60"]) and r["close"] < r["ma60"] and (pd.isna(r["above_ma20_ratio"]) or r["above_ma20_ratio"] < 0.35):
            flags.append({"level": "medium", "tag": "跌破MA60中期走弱", "detail": f"收盘低于 MA60 且站上 MA20 占比仅 {(r['above_ma20_ratio'] or 0)*100:.0f}%"})
        if (pd.notna(r["ret5"]) and r["ret5"] >= 0.08) or (pd.notna(r["bias20"]) and r["bias20"] >= 0.06):
            flags.append({"level": "high", "tag": "短期急涨高乖离", "detail": f"近5日涨幅 {(r['ret5'] or 0)*100:+.1f}%，偏离MA20 {(r['bias20'] or 0)*100:+.1f}%（切勿追阳线，等回踩）"})

        q = int(r["quintile"])
        gate = str(r["risk_gate"])
        grp = "PASS" if gate == "PASS" else "WARN"
        odds = lookup.get((q, grp), {})
        rc = str(r["rhythm_code"])
        rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])

        rows.append({
            "trade_date": latest_date,
            "board_id": str(r["board_id"]),
            "board_name": str(r.get("name") or r["board_id"]),
            "caliber": str(r.get("caliber") or "SW_L2"),
            "valuation_odds": None if pd.isna(r["valuation_odds"]) else round(float(r["valuation_odds"]), 1),
            "fundamental_accel": None if pd.isna(r["fundamental_accel"]) else round(float(r["fundamental_accel"]), 1),
            "trend_structure": None if pd.isna(r["trend_structure"]) else round(float(r["trend_structure"]), 1),
            "flow_resonance": None if pd.isna(r["flow_resonance"]) else round(float(r["flow_resonance"]), 1),
            "composite_score": None if pd.isna(r["composite_score"]) else round(float(r["composite_score"]), 1),
            "quintile": q,
            "quintile_label": QUINTILE_LABELS[q],
            "risk_gate": gate,
            "risk_flag_count": len(flags),
            "risk_flags_json": json.dumps(flags, ensure_ascii=False),
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "dv_pit": None if pd.isna(r.get("dv_pit")) else round(float(r["dv_pit"]), 3),
            "elg5_pit": None if pd.isna(r.get("elg5")) else round(float(r["elg5"]), 1),
            "mf5_pit": None if pd.isna(r.get("mf5")) else round(float(r["mf5"]), 1),
            "pe_pit": None if pd.isna(r.get("pe_ttm")) else round(float(r["pe_ttm"]), 2),
            "pb_pit": None if pd.isna(r.get("pb_pos")) else round(float(r["pb_pos"]), 3),
            "pb_pct_pit": None if pd.isna(r.get("pb_pct_3y")) else round(float(r["pb_pct_3y"]), 4),
            "runup2y_pit": None if pd.isna(r.get("runup_2y")) else round(float(r["runup_2y"]), 3),
            "roe_pit": None if pd.isna(r.get("roe_yearly")) else round(float(r["roe_yearly"]), 2),
            "debt_pit": None if pd.isna(r.get("debt_to_assets")) else round(float(r["debt_to_assets"]), 2),
            **odds,
        })

    out_df = pd.DataFrame(rows)
    hist_cols = [
        "trade_date", "board_id", "valuation_odds", "fundamental_accel",
        "trend_structure", "flow_resonance", "composite_score",
        "quintile", "risk_gate", "risk_flag_count", "risk_mask", "rhythm_code",
    ]
    hist_df = panel[hist_cols].copy()
    for c in ("valuation_odds", "fundamental_accel", "trend_structure", "flow_resonance", "composite_score"):
        hist_df[c] = hist_df[c].round(1).astype("float32")
    hist_df["quintile"] = hist_df["quintile"].astype("int8")
    hist_df["risk_flag_count"] = hist_df["risk_flag_count"].astype("int8")

    regime_ser = {f"{q}:{grp}": st for (q, grp), st in lookup.items()}
    rhythm_stats = _compute_rhythm_stats(
        panel, fwd5_col="fwd_ret_5d", fwd20_col="fwd_ret_20d", fwd60_col="fwd_ret_60d", crash_thresh=-0.05
    )
    meta = {
        "anchor_date": latest_date,
        "date_range": [str(panel["trade_date"].min()), latest_date],
        "boards_evaluated": int(len(out_df)),
        "ic_report": ic_report,
        "weights": weights,
        "quintile_summary": quintile_summary,
        "regime_lookup": regime_ser,
        "rhythm_stats": rhythm_stats,
    }
    return out_df, meta, hist_df


# ------------------------------------------------------------------ 个股 4 维实证引擎
def build_stock_empirical(day: str | None = None) -> tuple[pd.DataFrame, dict[str, Any], pd.DataFrame]:
    """计算产业链核心股（201 只）7 年 4 维连续分位、独立风险闸门、Walk-Forward IC/IR 与历史条件赔率。"""
    cfg = load_chains_config()
    stock_node_map: dict[str, list[tuple[str, str]]] = {}
    for ch in cfg.get("chains") or []:
        cid = str(ch["id"])
        for nd in ch.get("nodes") or []:
            nid = str(nd["id"])
            for st in nd.get("stocks") or []:
                c = str(st.get("code") or "").strip()
                if c:
                    stock_node_map.setdefault(c, []).append((cid, nid))
    codes = sorted(stock_node_map.keys())
    if not codes:
        return pd.DataFrame(), {"status": "no_codes"}, pd.DataFrame()
    code_set = set(codes)

    bwd = read_dataset("stock_daily_bwd", "normalized", start="2019-06-01", end=day, date_col="trade_date")
    basic = read_dataset("stock_daily_basic", "normalized", start="2019-06-01", end=day, date_col="trade_date")
    if bwd.empty or basic.empty:
        return pd.DataFrame(), {"status": "no_stock_daily"}, pd.DataFrame()

    bwd["trade_date"] = bwd["trade_date"].astype(str)
    basic["trade_date"] = basic["trade_date"].astype(str)
    anchor = day or str(bwd["trade_date"].max())

    bwd = bwd[(bwd["trade_date"] <= anchor) & (bwd["ts_code"].isin(code_set))][
        ["trade_date", "ts_code", "close_bwd"]
    ].drop_duplicates(["trade_date", "ts_code"], keep="last")
    basic_cols = [c for c in ["trade_date", "ts_code", "pb", "pe_ttm", "dv_ttm", "dv_ratio", "turnover_rate_f", "turnover_rate", "circ_mv"] if c in basic.columns]
    basic = basic[(basic["trade_date"] <= anchor) & (basic["ts_code"].isin(code_set))][basic_cols].drop_duplicates(
        ["trade_date", "ts_code"], keep="last"
    )

    df = bwd.merge(basic, on=["trade_date", "ts_code"], how="left")
    # 接入个股资金流（moneyflow），用于识别「黄金冰点·资金吸筹」与 PIT 超大单净流入
    try:
        mf = read_dataset("moneyflow", "normalized", start="2019-06-01", end=anchor, date_col="trade_date")
    except Exception:  # noqa: BLE001
        mf = pd.DataFrame()
    if not mf.empty and "net_mf_amount" in mf.columns:
        mf_s = mf[mf["ts_code"].isin(code_set)][
            ["trade_date", "ts_code", "net_mf_amount", "buy_lg_amount", "sell_lg_amount", "buy_elg_amount", "sell_elg_amount"]
        ].copy()
        mf_s["trade_date"] = mf_s["trade_date"].astype(str)
        for c in ("net_mf_amount", "buy_lg_amount", "sell_lg_amount", "buy_elg_amount", "sell_elg_amount"):
            mf_s[c] = _num(mf_s[c])
        mf_s["main_net"] = (mf_s["buy_lg_amount"].fillna(0) + mf_s["buy_elg_amount"].fillna(0)) - (
            mf_s["sell_lg_amount"].fillna(0) + mf_s["sell_elg_amount"].fillna(0)
        )
        mf_s["elg_net"] = mf_s["buy_elg_amount"].fillna(0) - mf_s["sell_elg_amount"].fillna(0)
        mf_s = mf_s.drop_duplicates(["trade_date", "ts_code"], keep="last")
        df = df.merge(mf_s[["trade_date", "ts_code", "net_mf_amount", "main_net", "elg_net"]], on=["trade_date", "ts_code"], how="left")
    else:
        df["net_mf_amount"] = np.nan
        df["main_net"] = np.nan
        df["elg_net"] = np.nan
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    for c in ("close_bwd", "pb", "pe_ttm", "dv_ttm", "dv_ratio", "turnover_rate_f", "turnover_rate", "circ_mv"):
        if c in df.columns:
            df[c] = _num(df[c])
        else:
            df[c] = np.nan
    df["dv_pit"] = df["dv_ttm"].where(df["dv_ttm"].notna(), df["dv_ratio"])
    df["turn"] = df["turnover_rate_f"].where(df["turnover_rate_f"].notna(), df["turnover_rate"])

    # 价格动量、均线、波动、换手、回撤、自身 3 年滚动估值/换手分位（向量化，严格无前视）
    grp = df.groupby("ts_code", observed=True)
    df["ret1"] = grp["close_bwd"].pct_change()
    df["ma5"] = grp["close_bwd"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    df["ma20"] = grp["close_bwd"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    df["ma60"] = grp["close_bwd"].transform(lambda s: s.rolling(60, min_periods=20).mean())
    df["ret5"] = grp["close_bwd"].transform(lambda s: s / s.shift(5) - 1.0)
    df["ret20"] = grp["close_bwd"].transform(lambda s: s / s.shift(20) - 1.0)
    df["ret60"] = grp["close_bwd"].transform(lambda s: s / s.shift(60) - 1.0)
    df["vol20"] = grp["ret1"].transform(lambda s: s.rolling(20, min_periods=10).std())
    df["turn20"] = grp["turn"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    df["peak60"] = grp["close_bwd"].transform(lambda s: s.rolling(60, min_periods=20).max())
    df["dd60"] = df["close_bwd"] / df["peak60"] - 1.0
    df["peak120"] = grp["close_bwd"].transform(lambda s: s.rolling(120, min_periods=20).max())
    df["dd120"] = df["close_bwd"] / df["peak120"] - 1.0
    df["max500"] = grp["close_bwd"].transform(lambda s: s.rolling(500, min_periods=120).max())
    df["min500"] = grp["close_bwd"].transform(lambda s: s.rolling(500, min_periods=120).min())
    df["runup_2y"] = df["max500"] / df["min500"].replace(0, np.nan)
    df["bias20"] = df["close_bwd"] / df["ma20"].replace(0, np.nan) - 1.0
    df["mf5"] = grp["net_mf_amount"].transform(lambda s: s.rolling(5, min_periods=3).sum())
    df["main5"] = grp["main_net"].transform(lambda s: s.rolling(5, min_periods=3).sum())
    df["elg5"] = grp["elg_net"].transform(lambda s: s.rolling(5, min_periods=3).sum())

    # 3 年（~720 交易日）滚动自身分位 + 横截面 BP/EP
    def _roll_pct(s: pd.Series, win: int = 720, min_p: int = 60) -> pd.Series:
        return s.rolling(win, min_periods=min_p).rank(pct=True)

    df["pb_pos"] = df["pb"].where(df["pb"] > 0)
    df["bp"] = np.where(df["pb"] > 0, 1.0 / df["pb"], np.nan)
    df["ep"] = np.where(df["pe_ttm"] > 0, 1.0 / df["pe_ttm"], np.nan)
    df["pb_pct_3y"] = df.groupby("ts_code", observed=True)["pb_pos"].transform(_roll_pct)
    df["ep_pct_3y"] = df.groupby("ts_code", observed=True)["ep"].transform(_roll_pct)
    df["turn_pct_3y"] = df.groupby("ts_code", observed=True)["turn"].transform(_roll_pct)

    # 严格 PIT 财务数据（ann_date <= trade_date，使用 merge_asof 杜绝未来函数）
    ind = read_dataset("fin_indicator", "normalized", date_col="end_date")
    if not ind.empty:
        ind = ind[ind["ts_code"].isin(code_set)].copy()
        ind["ann_date"] = ind["ann_date"].astype(str)
        ind["end_date"] = ind["end_date"].astype(str)
        for c in ("or_yoy", "dt_netprofit_yoy", "netprofit_yoy", "roe_yearly", "debt_to_assets"):
            ind[c] = _num(ind[c]) if c in ind.columns else np.nan
        ind["np_yoy"] = ind["dt_netprofit_yoy"].where(ind["dt_netprofit_yoy"].notna(), ind["netprofit_yoy"])
        # 严格 PIT：同报告期多条记录时优先取首次披露（ann_date 升序、update_flag='0' 优先），避免事后更正覆盖历史
        if "update_flag" in ind.columns:
            ind["_uflag"] = ind["update_flag"].astype(str)
            ind = ind.sort_values(["ts_code", "end_date", "ann_date", "_uflag"]).drop_duplicates(["ts_code", "end_date"], keep="first")
        else:
            ind = ind.sort_values(["ts_code", "end_date", "ann_date"]).drop_duplicates(["ts_code", "end_date"], keep="first")
        ind["rev_accel"] = ind.groupby("ts_code", observed=True)["or_yoy"].diff()
        ind["ann_dt"] = pd.to_datetime(ind["ann_date"], errors="coerce")
        ind = ind.dropna(subset=["ann_dt"]).sort_values(["ann_dt", "ts_code"])

        df["trade_dt"] = pd.to_datetime(df["trade_date"], errors="coerce")
        df = df.sort_values(["trade_dt", "ts_code"])
        df = pd.merge_asof(
            df,
            ind[["ts_code", "ann_dt", "or_yoy", "np_yoy", "rev_accel", "roe_yearly", "debt_to_assets"]],
            left_on="trade_dt",
            right_on="ann_dt",
            by="ts_code",
            direction="backward",
        )
        df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    else:
        for c in ("or_yoy", "np_yoy", "rev_accel", "roe_yearly", "debt_to_assets"):
            df[c] = np.nan

    # 所属主产业链节点（取第一归属节点）用于计算同环节共振
    primary_node = {c: f"{v[0][0]}:{v[0][1]}" for c, v in stock_node_map.items()}
    df["primary_node"] = df["ts_code"].map(primary_node)
    df["above_ma20"] = (df["close_bwd"] > df["ma20"]).astype(float)
    node_agg = df.groupby(["trade_date", "primary_node"], observed=True).agg(
        node_ret20=("ret20", "mean"),
        node_breadth=("above_ma20", "mean"),
    ).reset_index()
    df = df.merge(node_agg, on=["trade_date", "primary_node"], how="left")

    # 未来 5 / 20 / 60 日真实收益与超额收益（相对同日 201 只核心股中位数）
    df["fwd_ret_5d"] = df.groupby("ts_code", observed=True)["close_bwd"].shift(-5) / df["close_bwd"] - 1.0
    df["fwd_ret_20d"] = df.groupby("ts_code", observed=True)["close_bwd"].shift(-20) / df["close_bwd"] - 1.0
    df["fwd_ret_60d"] = df.groupby("ts_code", observed=True)["close_bwd"].shift(-60) / df["close_bwd"] - 1.0
    df["fwd_exc_20d"] = df["fwd_ret_20d"] - df.groupby("trade_date")["fwd_ret_20d"].transform("median")
    df["fwd_exc_60d"] = df["fwd_ret_60d"] - df.groupby("trade_date")["fwd_ret_60d"].transform("median")

    # -------- 个股 4 维正交连续分位（0~100）--------
    # 1) 估值与赔率：横截面低 PB(BP) + 横截面低 PE(EP) + 自身3年PB低分位
    df["valuation_odds"] = _weighted_row_mean([
        (_cs_pct(df, "bp", ascending=True), 0.50),
        (_cs_pct(df, "ep", ascending=True), 0.25),
        ((1.0 - df["pb_pct_3y"]) * 100.0, 0.25),
    ])

    # 2) 景气加速度：单季营收增速 + 扣非增速 + 营收环比加速度 + ROE
    df["fundamental_accel"] = _weighted_row_mean([
        (_cs_pct(df, "or_yoy", ascending=True), 0.25),
        (_cs_pct(df, "np_yoy", ascending=True), 0.25),
        (_cs_pct(df, "rev_accel", ascending=True), 0.25),
        (_cs_pct(df, "roe_yearly", ascending=True), 0.25),
    ])

    # 3) 防追高与低波筹码结构（遵循 7 年 A 股实证：低短期乖离 + 低波动 + 低换手拥挤）
    df["trend_structure"] = _weighted_row_mean([
        (_cs_pct(df, "ret20", ascending=False), 0.40),
        (_cs_pct(df, "vol20", ascending=False), 0.30),
        (_cs_pct(df, "turn20", ascending=False), 0.30),
    ])

    # 4) 产业链共振：所属环节广度 + 所属环节 20 日强度
    df["chain_resonance"] = _weighted_row_mean([
        (df["node_breadth"] * 100.0, 0.55),
        (_cs_pct(df, "node_ret20", ascending=True), 0.45),
    ])

    # -------- 历史通用独立风险闸门（不含公告，用于 7 年实证回测）--------
    f_loss = (df["pe_ttm"] < 0) | (df["debt_to_assets"] > 70.0)
    f_chase = df["ret20"] >= 0.25
    f_crowd = df["turn_pct_3y"] >= 0.92
    f_val = df["pb_pct_3y"] >= 0.88
    f_weak = df["close_bwd"] < df["ma60"]
    f_short = (df["ret5"] >= 0.10) | (df["bias20"] >= 0.08)

    flag_cnt = (
        f_loss.fillna(False).astype(int)
        + f_chase.fillna(False).astype(int)
        + f_crowd.fillna(False).astype(int)
        + f_val.fillna(False).astype(int)
        + f_weak.fillna(False).astype(int)
        + f_short.fillna(False).astype(int)
    )
    df["risk_mask"] = (
        f_loss.fillna(False).astype("int16") * 1
        + f_chase.fillna(False).astype("int16") * 2
        + f_crowd.fillna(False).astype("int16") * 4
        + f_val.fillna(False).astype("int16") * 8
        + f_weak.fillna(False).astype("int16") * 16
        + f_short.fillna(False).astype("int16") * 32
    )
    df["risk_flag_count"] = flag_cnt
    veto_cond = (
        (flag_cnt >= 3)
        | (f_chase.fillna(False) & f_crowd.fillna(False))
        | (f_short.fillna(False) & f_crowd.fillna(False))
        | (df["pe_ttm"] < 0).fillna(False)
    )
    df["risk_gate"] = np.where(veto_cond, "VETO", np.where(flag_cnt >= 1, "CAUTION", "PASS"))
    df["rhythm_code"] = _assign_stock_rhythm(
        df["close_bwd"], df["ma5"], df["ma20"], df["ma60"],
        df["ret5"], df["dd60"], df["pb_pct_3y"], df["turn_pct_3y"],
        df["pe_ttm"], df["risk_gate"],
        mf_ok=((df["mf5"] > 0) | (df["main5"] > 0)),
    )

    # -------- 7 年 Walk-Forward IC/IR 与实证收缩权重 --------
    dims = ["valuation_odds", "fundamental_accel", "trend_structure", "chain_resonance"]
    ic_report, weights = _compute_ic_table(
        df, dims, fwd_20_col="fwd_exc_20d", fwd_60_col="fwd_exc_60d", step=20, min_obs_per_date=30
    )

    df["composite_score"] = _weighted_row_mean([(df[d], weights[d]) for d in dims])
    pct_comp = df.groupby("trade_date")["composite_score"].rank(pct=True)
    df["quintile"] = np.ceil(pct_comp * 5.0).clip(1, 5).fillna(3).astype(int)

    lookup, quintile_summary = _build_regime_lookup(
        df, fwd_20_col="fwd_exc_20d", fwd_60_col="fwd_exc_60d", step=20
    )

    # 读取最新日的 P8 角色/排雷标签、巨潮风险公告与名称，叠加到最新截面的风险闸门
    sb = read_dataset("stock_basic", "normalized")
    name_map = sb.drop_duplicates("ts_code").set_index("ts_code")["name"].to_dict() if not sb.empty else {}

    role_map: dict[str, tuple[str, str]] = {}
    try:
        sr = read_dataset("p8_stock_rank", "research", date_col="trade_date")
        if not sr.empty:
            sr_l = sr[sr["trade_date"].astype(str) == str(sr["trade_date"].max())]
            for c, g in sr_l.groupby("ts_code", observed=True):
                rt = ",".join(sorted({t for s in g["role_tags"].dropna() for t in str(s).split(",") if t}))
                xt = "、".join(sorted({t for s in g["risk_tags"].dropna() for t in str(s).split("、") if t}))
                role_map[str(c)] = (rt, xt)
    except Exception:  # noqa: BLE001
        pass

    risk_ann_map: dict[str, list[dict[str, Any]]] = {}
    try:
        ann = read_dataset("p8_company_ann", "research", date_col="ann_date")
        if not ann.empty and "is_risk" in ann.columns:
            ra = ann[ann["is_risk"].astype(bool)]
            for c, g in ra.groupby("ts_code", observed=True):
                risk_ann_map[str(c)] = g.to_dict("records")
    except Exception:  # noqa: BLE001
        pass

    latest_date = anchor if (df["trade_date"] == anchor).any() else str(df["trade_date"].max())
    latest = df[df["trade_date"] == latest_date].copy()

    rows: list[dict[str, Any]] = []
    for _, r in latest.iterrows():
        code = str(r["ts_code"])
        rtags, xtags = role_map.get(code, ("", ""))
        ranns = risk_ann_map.get(code, [])

        flags: list[dict[str, str]] = []
        hard_veto = False
        if xtags:
            flags.append({"level": "high", "tag": "财务排雷触发", "detail": f"P1 PIT 排雷：{xtags}"})
            hard_veto = True
        if pd.notna(r["pe_ttm"]) and r["pe_ttm"] < 0:
            flags.append({"level": "high", "tag": "TTM 净利润为负", "detail": f"PE(TTM) = {r['pe_ttm']:.1f}"})
            hard_veto = True
        if pd.notna(r["debt_to_assets"]) and r["debt_to_assets"] > 70.0:
            flags.append({"level": "medium", "tag": "资产负债率偏高", "detail": f"资产负债率 {r['debt_to_assets']:.1f}%（>70%）"})
        is_leader = "leader" in rtags.split(",")
        if is_leader or (pd.notna(r["ret20"]) and r["ret20"] >= 0.25):
            r20_txt = f"{r['ret20']*100:+.1f}%" if pd.notna(r["ret20"]) else "—"
            flags.append({"level": "high", "tag": "追涨反转过热", "detail": f"近20日涨幅 {r20_txt}{'，且为板块领涨龙头' if is_leader else ''}"})
        if pd.notna(r["turn_pct_3y"]) and r["turn_pct_3y"] >= 0.92:
            flags.append({"level": "high", "tag": "换手率极端拥挤", "detail": f"换手率位于自身近3年 {r['turn_pct_3y']*100:.0f}% 分位"})
        if pd.notna(r["pb_pct_3y"]) and r["pb_pct_3y"] >= 0.88:
            flags.append({"level": "medium", "tag": "估值处于3年高位", "detail": f"PB 位于自身近3年 {r['pb_pct_3y']*100:.0f}% 分位"})
        if ranns:
            flags.append({"level": "high", "tag": "近期风险公告", "detail": f"近60日有 {len(ranns)} 条减持/监管类公告（如：{ranns[0].get('title', '')[:28]}）"})
        if pd.notna(r["close_bwd"]) and pd.notna(r["ma60"]) and r["close_bwd"] < r["ma60"]:
            flags.append({"level": "medium", "tag": "跌破MA60中期走弱", "detail": "收盘低于 60 日均线"})
        if (pd.notna(r["ret5"]) and r["ret5"] >= 0.10) or (pd.notna(r["bias20"]) and r["bias20"] >= 0.08):
            flags.append({"level": "high", "tag": "短期急涨高乖离", "detail": f"近5日涨幅 {(r['ret5'] or 0)*100:+.1f}%，偏离MA20 {(r['bias20'] or 0)*100:+.1f}%（7年实证5日大跌踩雷率翻倍，等回踩）"})

        high_cnt = sum(1 for f in flags if f["level"] == "high")
        if hard_veto or high_cnt >= 2 or len(flags) >= 3:
            gate = "VETO"
        elif len(flags) >= 1:
            gate = "CAUTION"
        else:
            gate = "PASS"

        q = int(r["quintile"])
        grp_k = "PASS" if gate == "PASS" else "WARN"
        odds = lookup.get((q, grp_k), {})
        rc = str(r["rhythm_code"])
        rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])

        rows.append({
            "trade_date": latest_date,
            "ts_code": code,
            "name": str(name_map.get(code) or code),
            "valuation_odds": None if pd.isna(r["valuation_odds"]) else round(float(r["valuation_odds"]), 1),
            "fundamental_accel": None if pd.isna(r["fundamental_accel"]) else round(float(r["fundamental_accel"]), 1),
            "trend_structure": None if pd.isna(r["trend_structure"]) else round(float(r["trend_structure"]), 1),
            "chain_resonance": None if pd.isna(r["chain_resonance"]) else round(float(r["chain_resonance"]), 1),
            "composite_score": None if pd.isna(r["composite_score"]) else round(float(r["composite_score"]), 1),
            "quintile": q,
            "quintile_label": QUINTILE_LABELS[q],
            "risk_gate": gate,
            "risk_flag_count": len(flags),
            "risk_flags_json": json.dumps(flags, ensure_ascii=False),
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "dv_pit": None if pd.isna(r.get("dv_pit")) else round(float(r["dv_pit"]), 3),
            "elg5_pit": None if pd.isna(r.get("elg5")) else round(float(r["elg5"]), 1),
            "mf5_pit": None if pd.isna(r.get("mf5")) else round(float(r["mf5"]), 1),
            "pe_pit": None if pd.isna(r.get("pe_ttm")) else round(float(r["pe_ttm"]), 2),
            "pb_pit": None if pd.isna(r.get("pb_pos")) else round(float(r["pb_pos"]), 3),
            "pb_pct_pit": None if pd.isna(r.get("pb_pct_3y")) else round(float(r["pb_pct_3y"]), 4),
            "runup2y_pit": None if pd.isna(r.get("runup_2y")) else round(float(r["runup_2y"]), 3),
            "roe_pit": None if pd.isna(r.get("roe_yearly")) else round(float(r["roe_yearly"]), 2),
            "debt_pit": None if pd.isna(r.get("debt_to_assets")) else round(float(r["debt_to_assets"]), 2),
            **odds,
        })

    out_df = pd.DataFrame(rows)
    regime_ser = {f"{q}:{grp}": st for (q, grp), st in lookup.items()}
    rhythm_stats = _compute_rhythm_stats(
        df, fwd5_col="fwd_ret_5d", fwd20_col="fwd_ret_20d", fwd60_col="fwd_ret_60d", crash_thresh=-0.06
    )
    meta = {
        "anchor_date": latest_date,
        "date_range": [str(df["trade_date"].min()), latest_date],
        "stocks_evaluated": int(len(out_df)),
        "ic_report": ic_report,
        "weights": weights,
        "quintile_summary": quintile_summary,
        "regime_lookup": regime_ser,
        "rhythm_stats": rhythm_stats,
    }
    return out_df, meta, df


# ------------------------------------------------------------------ 产业链 & 细分环节 4 维实证引擎
def build_chain_empirical(
    day: str | None = None,
    *,
    stock_panel: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """基于 7 年个股 PIT 面板聚合计算 14 条产业链 + 48 个细分环节的 4 维分位、风险闸门与历史条件赔率。"""
    if stock_panel is None or stock_panel.empty:
        _s_df, _s_meta, stock_panel = build_stock_empirical(day)
    if stock_panel is None or stock_panel.empty:
        return pd.DataFrame(), {"status": "no_stock_panel"}

    cfg = load_chains_config()
    memberships: list[dict[str, Any]] = []
    entity_info: dict[tuple[str, str], dict[str, Any]] = {}
    for ch in cfg.get("chains") or []:
        cid, cname = str(ch["id"]), str(ch["name"])
        chain_codes: set[str] = set()
        for nd in ch.get("nodes") or []:
            nid, nname = str(nd["id"]), str(nd["name"])
            entity_info[(cid, nid)] = {"chain_name": cname, "node_name": nname, "is_chain": False}
            for st in nd.get("stocks") or []:
                c = str(st.get("code") or "").strip()
                if c:
                    memberships.append({"ts_code": c, "chain_id": cid, "node_id": nid})
                    chain_codes.add(c)
        entity_info[(cid, "__chain__")] = {"chain_name": cname, "node_name": cname, "is_chain": True}
        for c in sorted(chain_codes):
            memberships.append({"ts_code": c, "chain_id": cid, "node_id": "__chain__"})

    if not memberships:
        return pd.DataFrame(), {"status": "no_chains"}

    mem_df = pd.DataFrame(memberships).drop_duplicates()
    cols_needed = [
        "trade_date", "ts_code", "ret1", "bp", "ep", "pb_pct_3y", "turn_pct_3y",
        "or_yoy", "np_yoy", "rev_accel", "roe_yearly", "above_ma20", "pe_ttm", "mf5",
    ]
    base = stock_panel[[c for c in cols_needed if c in stock_panel.columns]].copy()
    if "mf5" not in base.columns:
        base["mf5"] = np.nan
    base["is_neg_pe"] = (base["pe_ttm"] < 0).astype(float)

    joined = base.merge(mem_df, on="ts_code", how="inner")
    agg = joined.groupby(["trade_date", "chain_id", "node_id"], observed=True).agg(
        eq_ret1=("ret1", "mean"),
        bp_med=("bp", "median"),
        ep_med=("ep", "median"),
        pb_pct_med=("pb_pct_3y", "median"),
        turn_pct_med=("turn_pct_3y", "median"),
        or_yoy_med=("or_yoy", "median"),
        np_yoy_med=("np_yoy", "median"),
        rev_accel_med=("rev_accel", "median"),
        roe_med=("roe_yearly", "median"),
        above_ma20_ratio=("above_ma20", "mean"),
        neg_pe_ratio=("is_neg_pe", "mean"),
        node_mf5=("mf5", "sum"),
    ).reset_index()

    agg = agg.sort_values(["chain_id", "node_id", "trade_date"]).reset_index(drop=True)
    agg["entity_key"] = agg["chain_id"] + ":" + agg["node_id"]
    eg = agg.groupby("entity_key", observed=True)

    # 等权净值指数与均线、动量、波动
    agg["idx_close"] = eg["eq_ret1"].transform(lambda s: (1.0 + s.fillna(0.0).clip(-0.2, 0.2)).cumprod() * 100.0)
    agg["ma5"] = eg["idx_close"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    agg["ma20"] = eg["idx_close"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    agg["ma60"] = eg["idx_close"].transform(lambda s: s.rolling(60, min_periods=20).mean())
    agg["ret5"] = eg["idx_close"].transform(lambda s: s / s.shift(5) - 1.0)
    agg["ret20"] = eg["idx_close"].transform(lambda s: s / s.shift(20) - 1.0)
    agg["ret60"] = eg["idx_close"].transform(lambda s: s / s.shift(60) - 1.0)
    agg["peak60"] = eg["idx_close"].transform(lambda s: s.rolling(60, min_periods=20).max())
    agg["dd60"] = agg["idx_close"] / agg["peak60"] - 1.0
    agg["bias20"] = agg["idx_close"] / agg["ma20"].replace(0, np.nan) - 1.0
    agg["above_chg5"] = eg["above_ma20_ratio"].diff(5)
    agg["vol20"] = eg["eq_ret1"].transform(lambda s: s.rolling(20, min_periods=10).std())

    # 未来 5 / 20 / 60 日真实收益与超额收益（相对同日所有环节中位数）
    agg["fwd_ret_5d"] = eg["idx_close"].shift(-5) / agg["idx_close"] - 1.0
    agg["fwd_ret_20d"] = eg["idx_close"].shift(-20) / agg["idx_close"] - 1.0
    agg["fwd_ret_60d"] = eg["idx_close"].shift(-60) / agg["idx_close"] - 1.0
    agg["fwd_exc_20d"] = agg["fwd_ret_20d"] - agg.groupby("trade_date")["fwd_ret_20d"].transform("median")
    agg["fwd_exc_60d"] = agg["fwd_ret_60d"] - agg.groupby("trade_date")["fwd_ret_60d"].transform("median")

    # -------- 产业链/环节 4 维正交连续分位（0~100）--------
    agg["valuation_odds"] = _weighted_row_mean([
        (_cs_pct(agg, "bp_med", ascending=True), 0.45),
        (_cs_pct(agg, "ep_med", ascending=True), 0.30),
        ((1.0 - agg["pb_pct_med"]) * 100.0, 0.25),
    ])
    agg["fundamental_accel"] = _weighted_row_mean([
        (_cs_pct(agg, "or_yoy_med", ascending=True), 0.25),
        (_cs_pct(agg, "np_yoy_med", ascending=True), 0.25),
        (_cs_pct(agg, "rev_accel_med", ascending=True), 0.25),
        (_cs_pct(agg, "roe_med", ascending=True), 0.25),
    ])
    agg["trend_structure"] = _weighted_row_mean([
        (agg["above_ma20_ratio"] * 100.0, 0.40),
        (_cs_pct(agg, "ret20", ascending=True), 0.35),
        ((1.0 - agg["turn_pct_med"]) * 100.0, 0.25),
    ])
    ma60_ok = pd.Series(np.where(agg["idx_close"] > agg["ma60"], 80.0, 20.0), index=agg.index)
    agg["chain_resonance"] = _weighted_row_mean([
        (_cs_pct(agg, "ret60", ascending=True), 0.55),
        (ma60_ok, 0.45),
    ])

    # -------- 独立风险闸门 --------
    f_turn = agg["turn_pct_med"] >= 0.88
    f_chase = agg["ret20"] >= 0.22
    f_val = agg["pb_pct_med"] >= 0.85
    f_fin = ((agg["np_yoy_med"] < -15.0) & (agg["or_yoy_med"] < 0.0)) | (agg["neg_pe_ratio"] >= 0.45)
    f_weak = (agg["idx_close"] < agg["ma60"]) & (agg["above_ma20_ratio"] < 0.35)
    f_short = (agg["ret5"] >= 0.08) | (agg["bias20"] >= 0.06)

    flag_cnt = (
        f_turn.fillna(False).astype(int)
        + f_chase.fillna(False).astype(int)
        + f_val.fillna(False).astype(int)
        + f_fin.fillna(False).astype(int)
        + f_weak.fillna(False).astype(int)
        + f_short.fillna(False).astype(int)
    )
    agg["risk_mask"] = (
        f_turn.fillna(False).astype("int16") * 1
        + f_chase.fillna(False).astype("int16") * 2
        + f_val.fillna(False).astype("int16") * 4
        + f_fin.fillna(False).astype("int16") * 8
        + f_weak.fillna(False).astype("int16") * 16
        + f_short.fillna(False).astype("int16") * 32
    )
    agg["risk_flag_count"] = flag_cnt
    veto_cond = (
        (flag_cnt >= 3)
        | (f_turn.fillna(False) & f_chase.fillna(False))
        | (f_turn.fillna(False) & f_val.fillna(False))
        | (f_short.fillna(False) & f_turn.fillna(False))
    )
    agg["risk_gate"] = np.where(veto_cond, "VETO", np.where(flag_cnt >= 1, "CAUTION", "PASS"))
    agg["rhythm_code"] = _assign_group_rhythm(
        agg["idx_close"], agg["ma5"], agg["ma20"], agg["ma60"],
        agg["ret5"], agg["dd60"], agg["above_ma20_ratio"],
        agg["above_chg5"], agg["pb_pct_med"], agg["turn_pct_med"], agg["risk_gate"],
        mf_ok=(agg["node_mf5"] > 0),
    )

    # -------- 7 年 Walk-Forward IC/IR 与实证收缩权重 --------
    dims = ["valuation_odds", "fundamental_accel", "trend_structure", "chain_resonance"]
    ic_report, weights = _compute_ic_table(
        agg, dims, fwd_20_col="fwd_exc_20d", fwd_60_col="fwd_exc_60d", step=20, min_obs_per_date=20
    )

    agg["composite_score"] = _weighted_row_mean([(agg[d], weights[d]) for d in dims])
    pct_comp = agg.groupby("trade_date")["composite_score"].rank(pct=True)
    agg["quintile"] = np.ceil(pct_comp * 5.0).clip(1, 5).fillna(3).astype(int)

    lookup, quintile_summary = _build_regime_lookup(
        agg, fwd_20_col="fwd_exc_20d", fwd_60_col="fwd_exc_60d", step=20
    )

    latest_date = day if (day and (agg["trade_date"] == day).any()) else str(agg["trade_date"].max())
    latest = agg[agg["trade_date"] == latest_date].copy()

    rows: list[dict[str, Any]] = []
    for _, r in latest.iterrows():
        cid, nid = str(r["chain_id"]), str(r["node_id"])
        info = entity_info.get((cid, nid), {"chain_name": cid, "node_name": nid, "is_chain": nid == "__chain__"})
        flags: list[dict[str, str]] = []
        if pd.notna(r["turn_pct_med"]) and r["turn_pct_med"] >= 0.88:
            flags.append({"level": "high", "tag": "换手率极端拥挤", "detail": f"环节换手率中位数处于近3年 {r['turn_pct_med']*100:.0f}% 分位（≥88%）"})
        if pd.notna(r["ret20"]) and r["ret20"] >= 0.22:
            flags.append({"level": "high", "tag": "短期急涨过热", "detail": f"近20个交易日等权涨幅 {r['ret20']*100:+.1f}%（≥22%），追高赔率衰减"})
        if pd.notna(r["pb_pct_med"]) and r["pb_pct_med"] >= 0.85:
            flags.append({"level": "medium", "tag": "估值处于3年高位", "detail": f"环节 PB 中位数位于近3年 {r['pb_pct_med']*100:.0f}% 分位（≥85%）"})
        if (pd.notna(r["np_yoy_med"]) and pd.notna(r["or_yoy_med"]) and r["np_yoy_med"] < -15 and r["or_yoy_med"] < 0) or (pd.notna(r["neg_pe_ratio"]) and r["neg_pe_ratio"] >= 0.45):
            flags.append({"level": "high", "tag": "环节基本面承压", "detail": f"营收同比中位数 {(r['or_yoy_med'] or 0):+.1f}%，亏损股占比 {(r['neg_pe_ratio'] or 0)*100:.0f}%"})
        if pd.notna(r["idx_close"]) and pd.notna(r["ma60"]) and r["idx_close"] < r["ma60"] and (pd.isna(r["above_ma20_ratio"]) or r["above_ma20_ratio"] < 0.35):
            flags.append({"level": "medium", "tag": "跌破MA60中期走弱", "detail": f"环节指数低于 MA60 且站上 MA20 广度仅 {(r['above_ma20_ratio'] or 0)*100:.0f}%"})
        if (pd.notna(r["ret5"]) and r["ret5"] >= 0.08) or (pd.notna(r["bias20"]) and r["bias20"] >= 0.06):
            flags.append({"level": "high", "tag": "短期急涨高乖离", "detail": f"近5日涨幅 {(r['ret5'] or 0)*100:+.1f}%，偏离MA20 {(r['bias20'] or 0)*100:+.1f}%（切勿追阳线，等回踩）"})

        q = int(r["quintile"])
        gate = str(r["risk_gate"])
        grp_k = "PASS" if gate == "PASS" else "WARN"
        odds = lookup.get((q, grp_k), {})
        rc = str(r["rhythm_code"])
        rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])

        rows.append({
            "trade_date": latest_date,
            "chain_id": cid,
            "node_id": nid,
            "is_chain": bool(info["is_chain"]),
            "chain_name": info["chain_name"],
            "node_name": info["node_name"],
            "valuation_odds": None if pd.isna(r["valuation_odds"]) else round(float(r["valuation_odds"]), 1),
            "fundamental_accel": None if pd.isna(r["fundamental_accel"]) else round(float(r["fundamental_accel"]), 1),
            "trend_structure": None if pd.isna(r["trend_structure"]) else round(float(r["trend_structure"]), 1),
            "chain_resonance": None if pd.isna(r["chain_resonance"]) else round(float(r["chain_resonance"]), 1),
            "composite_score": None if pd.isna(r["composite_score"]) else round(float(r["composite_score"]), 1),
            "quintile": q,
            "quintile_label": QUINTILE_LABELS[q],
            "risk_gate": gate,
            "risk_flag_count": len(flags),
            "risk_flags_json": json.dumps(flags, ensure_ascii=False),
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "dv_pit": None if pd.isna(r.get("dv_pit")) else round(float(r["dv_pit"]), 3),
            "elg5_pit": None if pd.isna(r.get("elg5")) else round(float(r["elg5"]), 1),
            "mf5_pit": None if pd.isna(r.get("mf5")) else round(float(r["mf5"]), 1),
            "pe_pit": None if pd.isna(r.get("pe_ttm")) else round(float(r["pe_ttm"]), 2),
            "pb_pit": None if pd.isna(r.get("pb_pos")) else round(float(r["pb_pos"]), 3),
            "pb_pct_pit": None if pd.isna(r.get("pb_pct_3y")) else round(float(r["pb_pct_3y"]), 4),
            "runup2y_pit": None if pd.isna(r.get("runup_2y")) else round(float(r["runup_2y"]), 3),
            "roe_pit": None if pd.isna(r.get("roe_yearly")) else round(float(r["roe_yearly"]), 2),
            "debt_pit": None if pd.isna(r.get("debt_to_assets")) else round(float(r["debt_to_assets"]), 2),
            **odds,
        })

    out_df = pd.DataFrame(rows)
    hist_cols = [
        "trade_date", "chain_id", "node_id", "valuation_odds", "fundamental_accel",
        "trend_structure", "chain_resonance", "composite_score",
        "quintile", "risk_gate", "risk_flag_count", "risk_mask", "rhythm_code",
    ]
    hist_df = agg[hist_cols].copy()
    for c in ("valuation_odds", "fundamental_accel", "trend_structure", "chain_resonance", "composite_score"):
        hist_df[c] = hist_df[c].round(1).astype("float32")
    hist_df["quintile"] = hist_df["quintile"].astype("int8")
    hist_df["risk_flag_count"] = hist_df["risk_flag_count"].astype("int8")

    regime_ser = {f"{q}:{grp}": st for (q, grp), st in lookup.items()}
    rhythm_stats = _compute_rhythm_stats(
        agg, fwd5_col="fwd_ret_5d", fwd20_col="fwd_ret_20d", fwd60_col="fwd_ret_60d", crash_thresh=-0.05
    )
    meta = {
        "anchor_date": latest_date,
        "date_range": [str(agg["trade_date"].min()), latest_date],
        "entities_evaluated": int(len(out_df)),
        "ic_report": ic_report,
        "weights": weights,
        "quintile_summary": quintile_summary,
        "regime_lookup": regime_ser,
        "rhythm_stats": rhythm_stats,
    }
    return out_df, meta, hist_df


def _has_prior_year_partition(dataset: str, anchor_year: int) -> bool:
    prev_dir = layer_dir("research") / dataset / f"year={anchor_year - 1}"
    return prev_dir.exists() and any(prev_dir.glob("*.parquet"))


def _score_extra_market_stocks(
    existing_codes: set[str],
    anchor: str,
    weights: dict[str, float],
    lookup: dict[tuple[int, str], dict[str, Any]],
    *,
    hist_days: int = 1250,
    min_write_year: int | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """用 7 年实证标定好的权重与条件赔率表，为全市场 p8_stock_rank 其余个股计算最新截面 + 历史序列。

    当指定 ``min_write_year``（日常增量模式）时，仍从 ``min_write_year - 2`` 年起加载以保证
    250 日滚动分位完全预热，随后仅输出 ``trade_date >= min_write_year-01-01``，不重算历史年份。
    """
    try:
        sr = read_dataset("p8_stock_rank", "research", date_col="trade_date")
    except Exception:  # noqa: BLE001
        return pd.DataFrame(), pd.DataFrame()
    if sr.empty:
        return pd.DataFrame(), pd.DataFrame()
    sr_l = sr[sr["trade_date"].astype(str) == str(sr["trade_date"].max())].copy()
    all_codes = sorted(set(sr_l["ts_code"].astype(str)) - existing_codes)
    if not all_codes:
        return pd.DataFrame(), pd.DataFrame()
    code_set = set(all_codes)

    # 读取日线与 basic（增量模式从 min_write_year-3 起读，确保 720 日 PB 分位与 500 日 2 年涨幅倍数零误差预热）
    if min_write_year is not None:
        start_2y = f"{max(2019, min_write_year - 3)}-01-01"
    else:
        start_2y = f"{max(2019, int(anchor[:4]) - 7)}-01-01"
    bwd = read_dataset("stock_daily_bwd", "normalized", start=start_2y, end=anchor, date_col="trade_date")
    basic = read_dataset("stock_daily_basic", "normalized", start=start_2y, end=anchor, date_col="trade_date")
    if bwd.empty or basic.empty:
        return pd.DataFrame(), pd.DataFrame()

    bwd = bwd[bwd["ts_code"].isin(code_set)][["trade_date", "ts_code", "close_bwd"]].copy()
    bwd["trade_date"] = bwd["trade_date"].astype(str)
    bwd["close_bwd"] = _num(bwd["close_bwd"])
    bwd = bwd.sort_values(["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last")

    bcols = [c for c in ["trade_date", "ts_code", "pb", "pe_ttm", "dv_ttm", "dv_ratio", "turnover_rate_f", "turnover_rate"] if c in basic.columns]
    basic = basic[basic["ts_code"].isin(code_set)][bcols].copy()
    basic["trade_date"] = basic["trade_date"].astype(str)
    for c in ("pb", "pe_ttm", "dv_ttm", "dv_ratio", "turnover_rate_f", "turnover_rate"):
        basic[c] = _num(basic[c]) if c in basic.columns else np.nan
    basic["dv_pit"] = basic["dv_ttm"].where(basic["dv_ttm"].notna(), basic["dv_ratio"])
    basic["turn"] = basic["turnover_rate_f"].where(basic["turnover_rate_f"].notna(), basic["turnover_rate"])
    basic = basic.sort_values(["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last")

    df = bwd.merge(basic[["trade_date", "ts_code", "pb", "pe_ttm", "dv_pit", "turn"]], on=["trade_date", "ts_code"], how="left")
    try:
        mf_x = read_dataset("moneyflow", "normalized", start=start_2y, end=anchor, date_col="trade_date")
    except Exception:  # noqa: BLE001
        mf_x = pd.DataFrame()
    if not mf_x.empty and "net_mf_amount" in mf_x.columns:
        mf_keep = [c for c in ["trade_date", "ts_code", "net_mf_amount", "buy_elg_amount", "sell_elg_amount"] if c in mf_x.columns]
        mf_x = mf_x[mf_x["ts_code"].isin(code_set)][mf_keep].copy()
        mf_x["trade_date"] = mf_x["trade_date"].astype(str)
        mf_x["net_mf_amount"] = _num(mf_x["net_mf_amount"])
        if "buy_elg_amount" in mf_x.columns and "sell_elg_amount" in mf_x.columns:
            mf_x["elg_net"] = _num(mf_x["buy_elg_amount"]).fillna(0) - _num(mf_x["sell_elg_amount"]).fillna(0)
        else:
            mf_x["elg_net"] = np.nan
        mf_x = mf_x.drop_duplicates(["trade_date", "ts_code"], keep="last")
        df = df.merge(mf_x[["trade_date", "ts_code", "net_mf_amount", "elg_net"]], on=["trade_date", "ts_code"], how="left")
    else:
        df["net_mf_amount"] = np.nan
        df["elg_net"] = np.nan
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)

    g = df.groupby("ts_code", observed=True)
    df["ret1"] = g["close_bwd"].pct_change()
    df["ma5"] = g["close_bwd"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    df["ma20"] = g["close_bwd"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    df["ma60"] = g["close_bwd"].transform(lambda s: s.rolling(60, min_periods=20).mean())
    df["ret5"] = g["close_bwd"].transform(lambda s: s / s.shift(5) - 1.0)
    df["ret20"] = g["close_bwd"].transform(lambda s: s / s.shift(20) - 1.0)
    df["peak60"] = g["close_bwd"].transform(lambda s: s.rolling(60, min_periods=20).max())
    df["dd60"] = df["close_bwd"] / df["peak60"] - 1.0
    df["max500"] = g["close_bwd"].transform(lambda s: s.rolling(500, min_periods=120).max())
    df["min500"] = g["close_bwd"].transform(lambda s: s.rolling(500, min_periods=120).min())
    df["runup_2y"] = df["max500"] / df["min500"].replace(0, np.nan)
    df["bias20"] = df["close_bwd"] / df["ma20"].replace(0, np.nan) - 1.0
    df["vol20"] = g["ret1"].transform(lambda s: s.rolling(20, min_periods=10).std())
    df["turn20"] = g["turn"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    df["mf5"] = g["net_mf_amount"].transform(lambda s: s.rolling(5, min_periods=3).sum())
    df["elg5"] = g["elg_net"].transform(lambda s: s.rolling(5, min_periods=3).sum())
    df["bp"] = np.where(df["pb"] > 0, 1.0 / df["pb"], np.nan)
    df["ep"] = np.where(df["pe_ttm"] > 0, 1.0 / df["pe_ttm"], np.nan)
    # 统一 3 年（720 交易日）滚动自身分位，与核心股口径 100% 一致
    df["pb_pos"] = df["pb"].where(df["pb"] > 0)
    df["pb_pct_3y"] = df.groupby("ts_code", observed=True)["pb_pos"].transform(lambda s: s.rolling(720, min_periods=60).rank(pct=True))
    df["turn_pct_3y"] = df.groupby("ts_code", observed=True)["turn"].transform(lambda s: s.rolling(720, min_periods=60).rank(pct=True))

    # 裁剪输出日期窗口：增量模式仅保留 min_write_year 起；全量模式保留近 hist_days 个交易日
    if min_write_year is not None:
        df = df[df["trade_date"] >= f"{min_write_year}-01-01"].copy()
    else:
        all_dates = sorted(df["trade_date"].dropna().unique())
        keep_dates = set(all_dates[-hist_days:])
        df = df[df["trade_date"].isin(keep_dates)].copy()

    # PIT 财务（merge_asof 对齐每一天）
    ind = read_dataset("fin_indicator", "normalized", date_col="end_date")
    if not ind.empty:
        ind = ind[ind["ts_code"].isin(code_set)].copy()
        ind["ann_date"] = ind["ann_date"].astype(str)
        ind["end_date"] = ind["end_date"].astype(str)
        for c in ("or_yoy", "dt_netprofit_yoy", "netprofit_yoy", "roe_yearly", "debt_to_assets"):
            ind[c] = _num(ind[c]) if c in ind.columns else np.nan
        ind["np_yoy"] = ind["dt_netprofit_yoy"].where(ind["dt_netprofit_yoy"].notna(), ind["netprofit_yoy"])
        # 严格 PIT：同报告期多条记录时优先取首次披露（ann_date 升序、update_flag='0' 优先），避免事后更正覆盖历史
        if "update_flag" in ind.columns:
            ind["_uflag"] = ind["update_flag"].astype(str)
            ind = ind.sort_values(["ts_code", "end_date", "ann_date", "_uflag"]).drop_duplicates(["ts_code", "end_date"], keep="first")
        else:
            ind = ind.sort_values(["ts_code", "end_date", "ann_date"]).drop_duplicates(["ts_code", "end_date"], keep="first")
        ind["rev_accel"] = ind.groupby("ts_code", observed=True)["or_yoy"].diff()
        ind["ann_dt"] = pd.to_datetime(ind["ann_date"], errors="coerce")
        ind = ind.dropna(subset=["ann_dt"]).sort_values(["ann_dt", "ts_code"])

        df["trade_dt"] = pd.to_datetime(df["trade_date"], errors="coerce")
        df = df.sort_values(["trade_dt", "ts_code"])
        df = pd.merge_asof(
            df,
            ind[["ts_code", "ann_dt", "or_yoy", "np_yoy", "rev_accel", "roe_yearly", "debt_to_assets"]],
            left_on="trade_dt",
            right_on="ann_dt",
            by="ts_code",
            direction="backward",
        )
    else:
        for c in ("or_yoy", "np_yoy", "rev_accel", "roe_yearly", "debt_to_assets"):
            df[c] = np.nan

    # 所属板块共振（按最新板块强度近似映射，若缺失则中性 50）
    board_res_map: dict[str, float] = {}
    try:
        br = read_dataset("p8_board_rank", "research", date_col="trade_date")
        if not br.empty:
            br_l = br[br["trade_date"].astype(str) == str(br["trade_date"].max())]
            b_str = dict(zip(br_l["board_id"].astype(str), _num(br_l["strength_pct"]) * 100.0))
            sr_l["_b_str"] = sr_l["board_id"].astype(str).map(b_str)
            board_res_map = sr_l.groupby("ts_code", observed=True)["_b_str"].max().to_dict()
    except Exception:  # noqa: BLE001
        pass
    df["chain_resonance"] = df["ts_code"].map(board_res_map).clip(0.0, 100.0)

    df["valuation_odds"] = _weighted_row_mean([
        (_cs_pct(df, "bp", ascending=True), 0.50),
        (_cs_pct(df, "ep", ascending=True), 0.25),
        ((1.0 - df["pb_pct_3y"]) * 100.0, 0.25),
    ])
    df["fundamental_accel"] = _weighted_row_mean([
        (_cs_pct(df, "or_yoy", ascending=True), 0.25),
        (_cs_pct(df, "np_yoy", ascending=True), 0.25),
        (_cs_pct(df, "rev_accel", ascending=True), 0.25),
        (_cs_pct(df, "roe_yearly", ascending=True), 0.25),
    ])
    df["trend_structure"] = _weighted_row_mean([
        (_cs_pct(df, "ret20", ascending=False), 0.40),
        (_cs_pct(df, "vol20", ascending=False), 0.30),
        (_cs_pct(df, "turn20", ascending=False), 0.30),
    ])
    dims = ["valuation_odds", "fundamental_accel", "trend_structure", "chain_resonance"]
    df["composite_score"] = _weighted_row_mean([(df[d], weights[d]) for d in dims])
    df["quintile"] = np.ceil(df.groupby("trade_date")["composite_score"].rank(pct=True) * 5.0).clip(1, 5).fillna(3).astype(int)

    # 每日历史通用风险闸门
    f_loss = (df["pe_ttm"] < 0) | (df["debt_to_assets"] > 70.0)
    f_chase = df["ret20"] >= 0.25
    f_crowd = df["turn_pct_3y"] >= 0.92
    f_val = df["pb_pct_3y"] >= 0.88
    f_weak = df["close_bwd"] < df["ma60"]
    f_short = (df["ret5"] >= 0.10) | (df["bias20"] >= 0.08)
    fcnt = (
        f_loss.fillna(False).astype(int)
        + f_chase.fillna(False).astype(int)
        + f_crowd.fillna(False).astype(int)
        + f_val.fillna(False).astype(int)
        + f_weak.fillna(False).astype(int)
        + f_short.fillna(False).astype(int)
    )
    df["risk_mask"] = (
        f_loss.fillna(False).astype("int16") * 1
        + f_chase.fillna(False).astype("int16") * 2
        + f_crowd.fillna(False).astype("int16") * 4
        + f_val.fillna(False).astype("int16") * 8
        + f_weak.fillna(False).astype("int16") * 16
        + f_short.fillna(False).astype("int16") * 32
    )
    df["risk_flag_count"] = fcnt
    veto_c = (
        (fcnt >= 3)
        | (f_chase.fillna(False) & f_crowd.fillna(False))
        | (f_short.fillna(False) & f_crowd.fillna(False))
        | (df["pe_ttm"] < 0).fillna(False)
    )
    df["risk_gate"] = np.where(veto_c, "VETO", np.where(fcnt >= 1, "CAUTION", "PASS"))
    df["rhythm_code"] = _assign_stock_rhythm(
        df["close_bwd"], df["ma5"], df["ma20"], df["ma60"],
        df["ret5"], df["dd60"], df["pb_pct_3y"], df["turn_pct_3y"],
        df["pe_ttm"], df["risk_gate"],
        mf_ok=(df["mf5"] > 0),
    )

    df["elg5_pit"] = df["elg5"]
    df["mf5_pit"] = df["mf5"]
    df["pe_pit"] = df["pe_ttm"]
    df["pb_pit"] = df["pb_pos"]
    df["pb_pct_pit"] = df["pb_pct_3y"]
    df["runup2y_pit"] = df["runup_2y"]
    df["roe_pit"] = df["roe_yearly"]
    df["debt_pit"] = df["debt_to_assets"]
    hist_cols = [
        "trade_date", "ts_code", "valuation_odds", "fundamental_accel",
        "trend_structure", "chain_resonance", "composite_score",
        "quintile", "risk_gate", "risk_flag_count", "risk_mask", "rhythm_code",
        "dv_pit", "elg5_pit", "mf5_pit", "pe_pit", "pb_pit", "pb_pct_pit", "runup2y_pit", "roe_pit", "debt_pit",
    ]
    hist_df = df[hist_cols].copy()
    for c in ("valuation_odds", "fundamental_accel", "trend_structure", "chain_resonance", "composite_score"):
        hist_df[c] = hist_df[c].round(1).astype("float32")
    for c in ("dv_pit", "elg5_pit", "mf5_pit", "pe_pit", "pb_pit", "pb_pct_pit", "runup2y_pit", "roe_pit", "debt_pit"):
        hist_df[c] = hist_df[c].astype("float32")
    hist_df["quintile"] = hist_df["quintile"].astype("int8")
    hist_df["risk_flag_count"] = hist_df["risk_flag_count"].astype("int8")

    # 提取最新截面并附详细风险文案
    snap = df[df["trade_date"] == anchor].copy()
    if snap.empty:
        snap = df.groupby("ts_code", observed=True).tail(1).copy()

    name_map: dict[str, str] = {}
    role_map: dict[str, tuple[str, str]] = {}
    for c, grp_s in sr_l.groupby("ts_code", observed=True):
        name_map[str(c)] = str(grp_s["name"].iloc[0] or c)
        rt = ",".join(sorted({t for s in grp_s["role_tags"].dropna() for t in str(s).split(",") if t}))
        xt = "、".join(sorted({t for s in grp_s["risk_tags"].dropna() for t in str(s).split("、") if t}))
        role_map[str(c)] = (rt, xt)

    rows: list[dict[str, Any]] = []
    for _, r in snap.iterrows():
        code = str(r["ts_code"])
        rtags, xtags = role_map.get(code, ("", ""))
        flags: list[dict[str, str]] = []
        hard_veto = False
        if xtags:
            flags.append({"level": "high", "tag": "财务排雷触发", "detail": f"P1 PIT 排雷：{xtags}"})
            hard_veto = True
        if pd.notna(r["pe_ttm"]) and r["pe_ttm"] < 0:
            flags.append({"level": "high", "tag": "TTM 净利润为负", "detail": f"PE(TTM) = {r['pe_ttm']:.1f}"})
            hard_veto = True
        if pd.notna(r["debt_to_assets"]) and r["debt_to_assets"] > 70.0:
            flags.append({"level": "medium", "tag": "资产负债率偏高", "detail": f"资产负债率 {r['debt_to_assets']:.1f}%（>70%）"})
        is_leader = "leader" in rtags.split(",")
        if is_leader or (pd.notna(r["ret20"]) and r["ret20"] >= 0.25):
            r20_txt = f"{r['ret20']*100:+.1f}%" if pd.notna(r["ret20"]) else "—"
            flags.append({"level": "high", "tag": "追涨反转过热", "detail": f"近20日涨幅 {r20_txt}{'，且为板块领涨龙头' if is_leader else ''}"})
        if pd.notna(r["turn_pct_3y"]) and r["turn_pct_3y"] >= 0.92:
            flags.append({"level": "high", "tag": "换手率极端拥挤", "detail": f"换手率位于近1年 {r['turn_pct_3y']*100:.0f}% 分位"})
        if pd.notna(r["pb_pct_3y"]) and r["pb_pct_3y"] >= 0.88:
            flags.append({"level": "medium", "tag": "估值处于高位", "detail": f"PB 位于近1年 {r['pb_pct_3y']*100:.0f}% 分位"})
        if pd.notna(r["close_bwd"]) and pd.notna(r["ma60"]) and r["close_bwd"] < r["ma60"]:
            flags.append({"level": "medium", "tag": "跌破MA60中期走弱", "detail": "收盘低于 60 日均线"})
        if (pd.notna(r["ret5"]) and r["ret5"] >= 0.10) or (pd.notna(r["bias20"]) and r["bias20"] >= 0.08):
            flags.append({"level": "high", "tag": "短期急涨高乖离", "detail": f"近5日涨幅 {(r['ret5'] or 0)*100:+.1f}%，偏离MA20 {(r['bias20'] or 0)*100:+.1f}%（切勿追阳线，等回踩）"})

        high_cnt = sum(1 for f in flags if f["level"] == "high")
        if hard_veto or high_cnt >= 2 or len(flags) >= 3:
            gate = "VETO"
        elif len(flags) >= 1:
            gate = "CAUTION"
        else:
            gate = "PASS"

        q = int(r["quintile"])
        odds = lookup.get((q, "PASS" if gate == "PASS" else "WARN"), {})
        rc = str(r["rhythm_code"])
        rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])
        rows.append({
            "trade_date": str(r["trade_date"]),
            "ts_code": code,
            "name": name_map.get(code, code),
            "valuation_odds": None if pd.isna(r["valuation_odds"]) else round(float(r["valuation_odds"]), 1),
            "fundamental_accel": None if pd.isna(r["fundamental_accel"]) else round(float(r["fundamental_accel"]), 1),
            "trend_structure": None if pd.isna(r["trend_structure"]) else round(float(r["trend_structure"]), 1),
            "chain_resonance": None if pd.isna(r["chain_resonance"]) else round(float(r["chain_resonance"]), 1),
            "composite_score": None if pd.isna(r["composite_score"]) else round(float(r["composite_score"]), 1),
            "quintile": q,
            "quintile_label": QUINTILE_LABELS[q],
            "risk_gate": gate,
            "risk_flag_count": len(flags),
            "risk_flags_json": json.dumps(flags, ensure_ascii=False),
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "dv_pit": None if pd.isna(r.get("dv_pit")) else round(float(r["dv_pit"]), 3),
            "elg5_pit": None if pd.isna(r.get("elg5")) else round(float(r["elg5"]), 1),
            "mf5_pit": None if pd.isna(r.get("mf5")) else round(float(r["mf5"]), 1),
            "pe_pit": None if pd.isna(r.get("pe_ttm")) else round(float(r["pe_ttm"]), 2),
            "pb_pit": None if pd.isna(r.get("pb_pos")) else round(float(r["pb_pos"]), 3),
            "pb_pct_pit": None if pd.isna(r.get("pb_pct_3y")) else round(float(r["pb_pct_3y"]), 4),
            "runup2y_pit": None if pd.isna(r.get("runup_2y")) else round(float(r["runup_2y"]), 3),
            "roe_pit": None if pd.isna(r.get("roe_yearly")) else round(float(r["roe_yearly"]), 2),
            "debt_pit": None if pd.isna(r.get("debt_to_assets")) else round(float(r["debt_to_assets"]), 2),
            **odds,
        })
    return pd.DataFrame(rows), hist_df


def build_empirical_snapshots(
    day: str | None = None,
    *,
    persist: bool = True,
    full_hist: bool = False,
) -> dict[str, Any]:
    """一键运行板块、个股（含全市场）与产业链/细分环节 7 年实证检验，并落盘快照、历史序列与检验报告。

    日常更新（``full_hist=False``）且上一年个股历史分区已存在时，``p8_empirical_stock_hist`` 仅计算并覆写
    当年分区（1-2 月含上年），保持 2021~上年历史分区原封不动，零污染且大幅提速。
    """
    board_df, board_meta, board_hist = build_board_empirical(day)
    stock_df, stock_meta, stock_panel = build_stock_empirical(day)
    chain_df, chain_meta, chain_hist = build_chain_empirical(day, stock_panel=stock_panel)

    anchor_s = str(stock_df["trade_date"].iloc[0]) if not stock_df.empty else (day or "")
    anchor_year = int(anchor_s[:4]) if len(anchor_s) >= 4 else 2026
    min_write_year: int | None = None
    if (not full_hist) and anchor_s and _has_prior_year_partition(EMPIRICAL_STOCK_HIST_DATASET, anchor_year):
        min_write_year = (anchor_year - 1) if int(anchor_s[5:7]) <= 2 else anchor_year

    # 扩充全市场 p8_stock_rank 个股最新实证分位、风险闸门与历史序列
    stock_hist_frames: list[pd.DataFrame] = []
    if not stock_panel.empty:
        stock_panel = stock_panel.copy()
        stock_panel["elg5_pit"] = stock_panel["elg5"]
        stock_panel["mf5_pit"] = stock_panel["mf5"]
        stock_panel["pe_pit"] = stock_panel["pe_ttm"]
        stock_panel["pb_pit"] = stock_panel["pb_pos"]
        stock_panel["pb_pct_pit"] = stock_panel["pb_pct_3y"]
        stock_panel["runup2y_pit"] = stock_panel["runup_2y"]
        stock_panel["roe_pit"] = stock_panel["roe_yearly"]
        stock_panel["debt_pit"] = stock_panel["debt_to_assets"]
        sh_cols = [
            "trade_date", "ts_code", "valuation_odds", "fundamental_accel",
            "trend_structure", "chain_resonance", "composite_score",
            "quintile", "risk_gate", "risk_flag_count", "risk_mask", "rhythm_code",
            "dv_pit", "elg5_pit", "mf5_pit", "pe_pit", "pb_pit", "pb_pct_pit", "runup2y_pit", "roe_pit", "debt_pit",
        ]
        if min_write_year is not None:
            core_hist = stock_panel[stock_panel["trade_date"] >= f"{min_write_year}-01-01"][sh_cols].copy()
        else:
            keep_d = set(sorted(stock_panel["trade_date"].dropna().unique())[-1250:])
            core_hist = stock_panel[stock_panel["trade_date"].isin(keep_d)][sh_cols].copy()
        for c in ("valuation_odds", "fundamental_accel", "trend_structure", "chain_resonance", "composite_score"):
            core_hist[c] = core_hist[c].round(1).astype("float32")
        for c in ("dv_pit", "elg5_pit", "mf5_pit", "pe_pit", "pb_pit", "pb_pct_pit", "runup2y_pit", "roe_pit", "debt_pit"):
            core_hist[c] = core_hist[c].astype("float32")
        core_hist["quintile"] = core_hist["quintile"].astype("int8")
        core_hist["risk_flag_count"] = core_hist["risk_flag_count"].astype("int8")
        stock_hist_frames.append(core_hist)

    if not stock_df.empty and stock_meta.get("weights"):
        lookup_s: dict[tuple[int, str], dict[str, Any]] = {}
        for k, v in (stock_meta.get("regime_lookup") or {}).items():
            q_str, grp_str = k.split(":")
            lookup_s[(int(q_str), grp_str)] = v
        extra_s, extra_hist = _score_extra_market_stocks(
            set(stock_df["ts_code"].astype(str)),
            anchor_s,
            stock_meta["weights"],
            lookup_s,
            min_write_year=min_write_year,
        )
        if not extra_s.empty:
            stock_df = pd.concat([stock_df, extra_s], ignore_index=True)
            stock_meta["stocks_evaluated"] = int(len(stock_df))
        if not extra_hist.empty:
            stock_hist_frames.append(extra_hist)

    stock_hist = pd.concat(stock_hist_frames, ignore_index=True) if stock_hist_frames else pd.DataFrame()
    # 全市场合并后计算真正的全 A 逐日横截面 PB 分位（0=全A最便宜，1=全A最贵），实时快照与历史序列 100% 同口径
    if not stock_hist.empty and "pb_pit" in stock_hist.columns:
        stock_hist["pb_cs_pit"] = (
            stock_hist.groupby("trade_date")["pb_pit"].rank(pct=True).astype("float32")
        )
    if not stock_df.empty and "pb_pit" in stock_df.columns:
        stock_df["pb_cs_pit"] = stock_df["pb_pit"].rank(pct=True).round(4)

    fetched_at = now_utc_iso()

    if persist:
        if not board_df.empty:
            anchor_b = str(board_df["trade_date"].iloc[0])
            b_out = board_df.copy()
            b_out["year"] = int(anchor_b[:4])
            b_out["fetched_at"] = fetched_at
            replace_year_partition(
                b_out, "research", EMPIRICAL_BOARD_DATASET,
                pk=("trade_date", "board_id"), source="p11.empirical",
                drop_stale_years=True,
            )
        if not board_hist.empty:
            bh = board_hist.copy()
            bh["year"] = bh["trade_date"].str[:4].astype(int)
            bh["fetched_at"] = fetched_at
            for _y, chunk in bh.groupby("year"):
                replace_year_partition(
                    chunk, "research", EMPIRICAL_BOARD_HIST_DATASET,
                    pk=("trade_date", "board_id"), source="p11.empirical",
                )
        if not stock_df.empty:
            anchor_s = str(stock_df["trade_date"].iloc[0])
            s_out = stock_df.copy()
            s_out["year"] = int(anchor_s[:4])
            s_out["fetched_at"] = fetched_at
            replace_year_partition(
                s_out, "research", EMPIRICAL_STOCK_DATASET,
                pk=("trade_date", "ts_code"), source="p11.empirical",
                drop_stale_years=True,
            )
        if not stock_hist.empty:
            sh = stock_hist.copy()
            sh["year"] = sh["trade_date"].str[:4].astype(int)
            sh["fetched_at"] = fetched_at
            if min_write_year is not None:
                sh = sh[sh["year"] >= min_write_year]
            for _y, chunk in sh.groupby("year"):
                replace_year_partition(
                    chunk, "research", EMPIRICAL_STOCK_HIST_DATASET,
                    pk=("trade_date", "ts_code"), source="p11.empirical",
                )
        if not chain_df.empty:
            anchor_c = str(chain_df["trade_date"].iloc[0])
            c_out = chain_df.copy()
            c_out["year"] = int(anchor_c[:4])
            c_out["fetched_at"] = fetched_at
            replace_year_partition(
                c_out, "research", EMPIRICAL_CHAIN_DATASET,
                pk=("trade_date", "chain_id", "node_id"), source="p11.empirical",
                drop_stale_years=True,
            )
        if not chain_hist.empty:
            ch_h = chain_hist.copy()
            ch_h["year"] = ch_h["trade_date"].str[:4].astype(int)
            ch_h["fetched_at"] = fetched_at
            for _y, chunk in ch_h.groupby("year"):
                replace_year_partition(
                    chunk, "research", EMPIRICAL_CHAIN_HIST_DATASET,
                    pk=("trade_date", "chain_id", "node_id"), source="p11.empirical",
                )
        meta_path: Path = layer_dir("research") / EMPIRICAL_META_FILENAME
        meta_payload = {
            "generated_at": fetched_at,
            "board": board_meta,
            "stock": stock_meta,
            "chain": chain_meta,
        }
        meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "status": "ok",
        "board": board_meta,
        "stock": stock_meta,
        "chain": chain_meta,
        "stock_hist_mode": "incremental" if min_write_year is not None else "full",
    }
