"""P8.5 每日机会与风险驾驶舱：透明 5+4 规则引擎。

设计原则（写死在 `docs/P8.5_DESIGN.md`，禁止看结果调参）：

* **没有黑盒总分**。``opportunity_readiness`` 就是 5 条机会条件里通过几条 × 20%，
  ``risk_level`` 就是 4 条红牌里触发几条 × 25%。每个数字都能被 9 个布尔项解释。
* **没有新接口**。全部输入来自已落盘的 ``board_dimension`` / ``board_trend`` /
  ``board_breadth`` / ``p7_role_snapshot`` / ``etf_board_map``。
* **没有未来数据**。所有分位都是 as-of 扩展分位（只用当日及之前），
  趋势/广度/高点全部基于「当日往前看」的窗口。

判定顺序严格按优先级互斥：风险预警 > 右侧机会 > 左侧击球 > 临界观察 > 趋势持有/常态观望。
"""

from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition
from .style import CYCLICAL, DIVIDEND, GROWTH, STYLE_LABEL, load_style_config, style_map

logger = get_logger(__name__)

DATASET = "p8_cockpit_snapshot"

# ---------------------------------------------------------------- 状态区
ZONE_RISK = "风险预警区"
ZONE_RIGHT = "右侧机会区"
ZONE_LEFT = "左侧击球区"
ZONE_EDGE = "临界观察区"
ZONE_TREND = "趋势持有区"
ZONE_NORMAL = "常态观望"

ZONE_ORDER = (ZONE_RISK, ZONE_RIGHT, ZONE_LEFT, ZONE_EDGE, ZONE_TREND, ZONE_NORMAL)

ZONE_SUBTITLE = {
    ZONE_RISK: "风险大于机会，警惕见顶 / 分批止盈",
    ZONE_RIGHT: "机会大于风险，弱转强点火确认",
    ZONE_LEFT: "赔率极高，底部时间换空间",
    ZONE_EDGE: "接近击球点或过热边缘，重点盯防",
    ZONE_TREND: "趋势延续中，拿住防频繁换手",
    ZONE_NORMAL: "无明确信号，保持观望",
}

OPP_KEYS = ("cond_val_low", "cond_crowd_low", "cond_trend_turn", "cond_breadth_up", "cond_flow_ok")
RISK_KEYS = ("flag_crowd_high", "flag_accel_high", "flag_breadth_div", "flag_leader_drop")

OPP_LABEL = {
    "cond_val_low": "赔率安全垫",
    "cond_crowd_low": "筹码冷清出清",
    "cond_trend_turn": "趋势弱转强",
    "cond_breadth_up": "内部广度扩散",
    "cond_flow_ok": "资金未背离",
}
RISK_LABEL = {
    "flag_crowd_high": "极度拥挤",
    "flag_accel_high": "加速赶顶",
    "flag_breadth_div": "指数广度顶背离",
    "flag_leader_drop": "龙头反杀 / 资金派发",
}

# 预注册阈值：集中在这一处，报告与 DESIGN 都引用它，禁止散落在代码里
THRESHOLDS: dict[str, float] = {
    "pb_low_cyclical": 0.20,
    "pb_low_dividend": 0.25,
    "dv_high_dividend": 0.70,
    "ep_high_growth": 0.70,
    "pb_low_growth": 0.25,
    "amt_share_low": 0.25,
    "breadth_up": 0.40,
    "breadth_gain10": 0.15,
    "mf_ok": 0.50,
    "crowd_high": 0.90,
    "accel_pct": 0.90,
    "short_surge_ret5": 0.08,   # 5 日急涨 >= 8%（7 年实证 5 日大跌踩雷率 14.9%）
    "short_bias20_high": 0.06,  # 收盘偏离 MA20 >= 6%（短期高乖离，禁追阳线）
    "near_high_gap": 0.01,
    "breadth_div_drop": 0.10,
    "leader_drop5": -0.05,
    "margin_high": 0.85,
    "mf_low": 0.30,
    "risk_high_level": 50.0,
    "ready_right": 60.0,
    "ready_edge": 40.0,
}

# 滞回防抖缓冲带（仅在传入 prev_state 时启用，减少临界点附近震荡闪烁）
HYSTERESIS: dict[str, float] = {
    "val_buf": 0.08,         # 估值分位退出缓冲（如 pb <= 0.20 进，> 0.28 才退）
    "crowd_buf": 0.05,       # 筹码冷清退出缓冲
    "ma20_exit_gap": -0.015, # 趋势弱转强已激活时，跌破 MA20 超 -1.5% 才退出
}

SHADOW_START = "2026-11-25"
EXPANDING_MIN_PERIODS = 60
ROLLING_WINDOW = 250


# ---------------------------------------------------------------- 纯函数
def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None


def _expanding_pct(s: pd.Series, window: int = ROLLING_WINDOW) -> pd.Series:
    """as-of 滚动分位（默认 250 交易日，与 dimensions.py 口径统一，只用当日及之前）。"""
    return pd.to_numeric(s, errors="coerce").rolling(
        window=window, min_periods=EXPANDING_MIN_PERIODS
    ).rank(pct=True)


def _level_label(p: float | None, *, low_good: bool = True) -> str:
    if p is None:
        return "缺失"
    bounds = (0.20, 0.40, 0.60, 0.80)
    names_low = ("极低", "偏低", "中性", "偏高", "极高")
    names_high = ("极低", "偏低", "中性", "偏高", "极高")
    for b, name in zip(bounds, names_low if low_good else names_high):
        if p <= b:
            return name
    return "极高"


def evaluate(
    m: Mapping[str, Any],
    *,
    prev_state: Mapping[str, Any] | None = None,
    market_state: str | None = None,
) -> dict[str, Any]:
    """单个板块的 5+4 判定（纯函数，输入为当日指标字典）。

    * 可选 ``prev_state``：传入前一日判定结果时启用滞回防抖（``HYSTERESIS``）；
    * 可选 ``market_state``：大盘处于 ``trend_bear`` 时收紧右侧机会区门槛（需 >=80% 而非 60%）。
    """
    t = THRESHOLDS
    h = HYSTERESIS
    prev = prev_state or {}
    style = m.get("style")
    q_pb, q_ep, q_dv = _num(m.get("q_pb")), _num(m.get("q_ep")), _num(m.get("q_dv"))
    q_amt, q_mf, q_margin = _num(m.get("q_amt_share")), _num(m.get("q_mf")), _num(m.get("q_margin"))

    # 1) 赔率安全垫：按风格取估值锚；缺失一律 False（不填默认通过）
    val_buf = h["val_buf"] if prev.get("cond_val_low") else 0.0
    if style == CYCLICAL:
        cond_val = q_pb is not None and q_pb <= t["pb_low_cyclical"] + val_buf
    elif style == DIVIDEND:
        cond_val = (q_pb is not None and q_pb <= t["pb_low_dividend"] + val_buf
                    and q_dv is not None and q_dv >= t["dv_high_dividend"] - val_buf)
    elif style == GROWTH:
        cond_val = ((q_ep is not None and q_ep >= t["ep_high_growth"] - val_buf)
                    or (q_pb is not None and q_pb <= t["pb_low_growth"] + val_buf))
    else:
        cond_val = False

    crowd_buf = h["crowd_buf"] if prev.get("cond_crowd_low") else 0.0
    cond_crowd = q_amt is not None and q_amt <= t["amt_share_low"] + crowd_buf

    close_gt = bool(m.get("close_over_ma20"))
    ma20_up = bool(m.get("ma20_rising"))
    cond_trend = close_gt and ma20_up
    if not cond_trend and prev.get("cond_trend_turn"):
        close_v, ma20_v = _num(m.get("close")), _num(m.get("ma20"))
        if close_v is not None and ma20_v is not None and ma20_v > 0:
            cond_trend = (close_v / ma20_v - 1.0) >= h["ma20_exit_gap"]

    above = _num(m.get("above_ma20_ratio"))
    chg10 = _num(m.get("above_ma20_chg10"))
    cond_breadth = (above is not None and above >= t["breadth_up"]) or (
        above is not None and chg10 is not None and chg10 >= t["breadth_gain10"]
    )

    # 红牌 4 先算一条，因为 cond_flow_ok 依赖它（资金未背离 = 没触发龙头反杀）
    leader_ret5 = _num(m.get("leader_ret5"))
    flag_leader = (leader_ret5 is not None and leader_ret5 < t["leader_drop5"]) or (
        q_margin is not None and q_margin >= t["margin_high"]
        and q_mf is not None and q_mf <= t["mf_low"]
    )

    cond_flow = (q_mf is not None and q_mf >= t["mf_ok"]) and not flag_leader

    ret5_v = _num(m.get("ret5"))
    close_v, ma20_v = _num(m.get("close")), _num(m.get("ma20"))
    bias20_v = (
        (close_v / ma20_v - 1.0)
        if (close_v is not None and ma20_v is not None and ma20_v > 0)
        else _num(m.get("bias20"))
    )
    flag_short_overheat = (
        (ret5_v is not None and ret5_v >= t["short_surge_ret5"])
        or (bias20_v is not None and bias20_v >= t["short_bias20_high"])
    )

    flags = {
        "flag_crowd_high": q_amt is not None and q_amt >= t["crowd_high"],
        "flag_accel_high": (
            (_num(m.get("ret20_pct")) is not None and _num(m.get("ret20_pct")) >= t["accel_pct"])
            or (_num(m.get("ma60_dev_pct")) is not None and _num(m.get("ma60_dev_pct")) >= t["accel_pct"])
            or flag_short_overheat
        ),
        "flag_breadth_div": bool(m.get("near_20d_high"))
        and _num(m.get("breadth_dd20")) is not None
        and _num(m.get("breadth_dd20")) >= t["breadth_div_drop"],
        "flag_leader_drop": bool(flag_leader),
    }

    opps = {
        "cond_val_low": bool(cond_val),
        "cond_crowd_low": bool(cond_crowd),
        "cond_trend_turn": bool(cond_trend),
        "cond_breadth_up": bool(cond_breadth),
        "cond_flow_ok": bool(cond_flow),
    }

    readiness = round(sum(opps.values()) / len(OPP_KEYS) * 100.0, 2)
    risk = round(sum(flags.values()) / len(RISK_KEYS) * 100.0, 2)

    zone = _zone(
        opps, risk, readiness, bool(m.get("in_pool")),
        market_state=market_state,
        short_overheat=flag_short_overheat,
    )
    return {
        "opportunity_readiness": readiness,
        "risk_level": risk,
        **opps,
        **flags,
        "zone_label": zone,
        "zone_subtitle": ZONE_SUBTITLE[zone],
    }


def _zone(
    opps: Mapping[str, bool],
    risk: float,
    readiness: float,
    in_pool: bool,
    *,
    market_state: str | None = None,
    short_overheat: bool = False,
) -> str:
    """五区互斥判定，顺序即优先级。"""
    t = THRESHOLDS
    if risk >= t["risk_high_level"]:
        return ZONE_RISK
    core = opps["cond_val_low"] or opps["cond_crowd_low"]
    ready_right = 80.0 if market_state == "trend_bear" else t["ready_right"]
    # 短期 5 日急涨或偏离 MA20 过大时，禁止进入右侧机会区，降级到临界观察区等回踩
    if (core and opps["cond_trend_turn"] and opps["cond_breadth_up"]
            and readiness >= ready_right and not short_overheat):
        return ZONE_RIGHT
    if opps["cond_val_low"] and opps["cond_crowd_low"] and not opps["cond_trend_turn"]:
        return ZONE_LEFT
    if readiness >= t["ready_edge"] or risk == 25.0:
        return ZONE_EDGE
    if in_pool and risk < t["risk_high_level"]:
        return ZONE_TREND
    return ZONE_NORMAL


# ---------------------------------------------------------------- 人话提示
def _pp(x: float | None, digits: int = 1) -> str:
    """分位差 / 广度差：百分点，取绝对值（文案已说明方向）。"""
    return "—" if x is None else f"{abs(x) * 100:.{digits}f}pp"


def _sgn(x: float | None, digits: int = 1) -> str:
    """带符号的百分点差（如广度 10 日变化）：正负本身是信息，不能取绝对值。"""
    return "—" if x is None else f"{x * 100:+.{digits}f}pp"


def _pct(x: float | None, digits: int = 1) -> str:
    """价格相对差：百分比（不是百分点），带符号。"""
    return "—" if x is None else f"{x * 100:+.{digits}f}%"


def _p0(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.0f}%"


def _met_items(m: Mapping[str, Any], ev: Mapping[str, Any]) -> list[str]:
    t = THRESHOLDS
    out: list[str] = []
    style = m.get("style")
    if ev["cond_val_low"]:
        q_pb, q_ep, q_dv = _num(m.get("q_pb")), _num(m.get("q_ep")), _num(m.get("q_dv"))
        if style == GROWTH and q_ep is not None and q_ep >= t["ep_high_growth"]:
            out.append(f"EP分位 {_p0(q_ep)}（盈利收益率高，赔率足）")
        elif style == DIVIDEND:
            out.append(f"PB分位 {_p0(q_pb)}（低）+ 股息分位 {_p0(q_dv)}（高）")
        else:
            out.append(f"PB分位 {_p0(q_pb)}（{_level_label(q_pb)}）")
    if ev["cond_crowd_low"]:
        out.append(f"成交额占比分位 {_p0(_num(m.get('q_amt_share')))}（冷清，筹码未拥挤）")
    if ev["cond_trend_turn"]:
        ma20 = _num(m.get("ma20"))
        close = _num(m.get("close"))
        above = (close / ma20 - 1.0) if (ma20 and close) else None
        out.append(f"站上MA20 {_pct(above)}，且MA20向上（5日转头）")
    if ev["cond_breadth_up"]:
        out.append(f"广度 {_p0(_num(m.get('above_ma20_ratio')))}（站上MA20成分占比）")
    if ev["cond_flow_ok"]:
        out.append(f"主力资金分位 {_p0(_num(m.get('q_mf')))}（未背离）")
    if ev["flag_crowd_high"]:
        out.append(f"成交额占比分位 {_p0(_num(m.get('q_amt_share')))}（极度拥挤）")
    if ev["flag_accel_high"]:
        out.append(f"20日涨幅分位 {_p0(_num(m.get('ret20_pct')))} / 偏离MA60分位 {_p0(_num(m.get('ma60_dev_pct')))}（加速赶顶）")
    if ev["flag_breadth_div"]:
        out.append(f"广度较20日峰值回落 {_pp(_num(m.get('breadth_dd20')))}，价格仍在20日高点附近（顶背离）")
    if ev["flag_leader_drop"]:
        lr = _num(m.get("leader_ret5"))
        if lr is not None and lr < t["leader_drop5"]:
            out.append(f"板块龙头近5日中位 {_pct(lr)}（龙头反杀）")
        else:
            out.append(f"融资分位 {_p0(_num(m.get('q_margin')))} + 主力资金 {_p0(_num(m.get('q_mf')))}（资金派发）")
    return out


def _gap_items(m: Mapping[str, Any], ev: Mapping[str, Any]) -> list[str]:
    """逐条给出「差什么」，带实时差值。"""
    t = THRESHOLDS
    style = m.get("style")
    out: list[str] = []
    if not ev["cond_val_low"]:
        q_pb, q_ep, q_dv = _num(m.get("q_pb")), _num(m.get("q_ep")), _num(m.get("q_dv"))
        if style == CYCLICAL:
            need = t["pb_low_cyclical"]
            out.append(f"PB分位 {_p0(q_pb)}（需 ≤{_p0(need)}"
                       + (f"，高出 {_pp(q_pb - need)}）" if q_pb is not None else "，缺失）"))
        elif style == DIVIDEND:
            parts = []
            if q_pb is None:
                parts.append("PB分位缺失")
            elif q_pb > t["pb_low_dividend"]:
                parts.append(f"PB分位 {_p0(q_pb)}（需 ≤{_p0(t['pb_low_dividend'])}，高出 {_pp(q_pb - t['pb_low_dividend'])}）")
            if q_dv is None:
                parts.append("股息分位缺失")
            elif q_dv < t["dv_high_dividend"]:
                parts.append(f"股息分位 {_p0(q_dv)}（需 ≥{_p0(t['dv_high_dividend'])}，差 {_pp(t['dv_high_dividend'] - q_dv)}）")
            out.append(" + ".join(parts) or "估值条件未达")
        else:
            if q_ep is None and q_pb is None:
                out.append("EP/PB 分位均缺失，无法判定赔率")
            else:
                out.append(f"EP分位 {_p0(q_ep)}（需 ≥{_p0(t['ep_high_growth'])}）/ PB分位 {_p0(q_pb)}（需 ≤{_p0(t['pb_low_growth'])}）")
    if not ev["cond_crowd_low"]:
        q_amt = _num(m.get("q_amt_share"))
        out.append(f"成交额占比分位 {_p0(q_amt)}（需 ≤{_p0(t['amt_share_low'])}"
                   + (f"，高出 {_pp(q_amt - t['amt_share_low'])}）" if q_amt is not None else "，缺失）"))
    if not ev["cond_trend_turn"]:
        ma20, close = _num(m.get("ma20")), _num(m.get("close"))
        ma20_5 = _num(m.get("ma20_5ago"))
        if not m.get("close_over_ma20") and ma20 and close:
            out.append(f"收盘低于MA20 {_pct(close / ma20 - 1.0)}")
        elif ma20 and ma20_5:
            out.append(f"MA20 仍在下行（5日 {_pct(ma20 / ma20_5 - 1.0)}）")
        else:
            out.append("MA20 方向未确认")
    if not ev["cond_breadth_up"]:
        above, chg10 = _num(m.get("above_ma20_ratio")), _num(m.get("above_ma20_chg10"))
        if above is None:
            out.append("广度数据缺失")
        else:
            out.append(f"广度仅 {_p0(above)}（距 {_p0(t['breadth_up'])} 差 "
                       f"{_pp(max(0.0, t['breadth_up'] - above))}，10日变化 {_sgn(chg10)}）")
    if not ev["cond_flow_ok"]:
        q_mf = _num(m.get("q_mf"))
        if q_mf is None:
            out.append("主力资金分位缺失")
        elif q_mf < t["mf_ok"]:
            out.append(f"主力资金分位 {_p0(q_mf)}（需 ≥{_p0(t['mf_ok'])}，差 {_pp(t['mf_ok'] - q_mf)}）")
        else:
            out.append("资金达标但触发龙头反杀红牌，暂不算资金未背离")
    return out


def _wait_text(zone: str, m: Mapping[str, Any], ev: Mapping[str, Any]) -> str:
    if zone == ZONE_RISK:
        return ("等拥挤度回落至70%以下或充分回调后再看，已有盈利注意分批兑现；"
                "不要在红牌未消化时加仓")
    if zone == ZONE_RIGHT:
        return "趋势已点火，可按计划分批参与；跌破MA20或广度回落至30%以下视为点火失败，减仓观察"
    if zone == ZONE_LEFT:
        return ("等放量站上MA20且广度回升至40%以上确认右侧点火，或按左侧计划分批逢低布局；"
                "左侧不追高、不满仓")
    if zone == ZONE_EDGE:
        gaps = _gap_items(m, ev)
        if ev["opportunity_readiness"] >= THRESHOLDS["ready_edge"]:
            return "离机会区只差最后一步：" + ("；".join(gaps[:2]) if gaps else "等待趋势与广度同时确认")
        return "只触发单条红牌，等该红牌解除或机会条件补足再看，别在临界位重仓"
    if zone == ZONE_TREND:
        return "W-buffer 持有中，趋势未破继续持有，跌出Top5再换手；不因短期波动频繁调仓"
    return "等待赔率或筹码条件进入区间；无信号时不动作就是最好的动作"


def humanize(m: Mapping[str, Any], ev: Mapping[str, Any]) -> dict[str, str]:
    met = _met_items(m, ev)
    gaps = _gap_items(m, ev)
    return {
        "met_conditions": "；".join(met) if met else "暂无达标项",
        "missing_conditions": "；".join(gaps[:4]) if gaps else "五项机会条件已全部达标",
        "wait_for_trigger": _wait_text(ev["zone_label"], m, ev),
    }


# ---------------------------------------------------------------- 特征装配
def anchor_date() -> str:
    """最近一个数据完整的交易日（理由见 ``rules.latest_complete_day``）。"""
    from .rules import latest_complete_day

    day, _meta = latest_complete_day()
    return day or ""


def _roles_all_boards(day: str, calendar: list[str]) -> pd.DataFrame:
    """用 P7 的**同一套锁定规则**给当日全部板块算角色标签。

    为什么不能只读 ``p7_role_snapshot``：那张表只覆盖 W-buffer 当期在池的 3 个板块
    （每周一次），拿它当全市场角色来源，等于让 98% 的板块永远触发不了「龙头反杀」红牌。
    这里直接调用 ``roles.build_role_snapshot``（P7 冻结代码，参数零改动）算一天。
    """
    from ..db.lake import read_dataset as _rd
    from ..research.roles import build_role_snapshot

    reg = _rd("p8_board_rank", "research", date_col="trade_date")
    if reg.empty:
        return pd.DataFrame()
    boards = sorted(reg["board_id"].astype(str).unique())
    sel = pd.DataFrame([{"rebalance_date": day, "next_date": day, "board_list": boards}])
    try:
        return build_role_snapshot(sel, calendar=calendar)
    except Exception as exc:  # noqa: BLE001 - 角色计算失败时降级到落盘快照
        logger.warning("全板块角色计算失败，降级用 p7 快照：%s", exc)
        return pd.DataFrame()


def _leader_ret5(day: str, calendar: list[str], roles: pd.DataFrame | None = None) -> pd.DataFrame:
    """板块内 leader 角色股近 5 日收益中位数（复权口径）。

    角色标签优先用当日全板块重算（P7 同规则），失败再退回 ``p7_role_snapshot`` 里
    最新一期 ≤ 当日的记录（那时只覆盖在池板块）。
    """
    if roles is None or roles.empty:
        roles = _roles_all_boards(day, calendar)

    if roles.empty or "is_leader" not in roles.columns:
        snap = read_dataset("p7_role_snapshot", "research", end=day, date_col="trade_date")
        if snap.empty:
            return pd.DataFrame(columns=["board_id", "leader_ret5", "leader_n"])
        last = str(snap["trade_date"].max())
        roles = snap[snap["trade_date"] == last]

    lead = roles[roles["is_leader"].fillna(False).astype(bool)]
    if lead.empty:
        return pd.DataFrame(columns=["board_id", "leader_ret5", "leader_n"])

    codes = sorted(lead["ts_code"].astype(str).unique())
    if day not in calendar:
        return pd.DataFrame(columns=["board_id", "leader_ret5", "leader_n"])
    i = calendar.index(day)
    start = calendar[max(0, i - 12)]

    px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
    adj = read_dataset("stock_adj_factor", "normalized", start=start, end=day, date_col="trade_date")
    if px.empty:
        return pd.DataFrame(columns=["board_id", "leader_ret5", "leader_n"])
    px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close"]].copy()
    px["close"] = pd.to_numeric(px["close"], errors="coerce")
    if not adj.empty:
        adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
        adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")
        px = px.merge(adj, on=["ts_code", "trade_date"], how="left")
        px = px.sort_values(["ts_code", "trade_date"], kind="mergesort")
        px["adj_factor"] = px.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
    else:
        px["adj_factor"] = 1.0
    px["px"] = px["close"] * px["adj_factor"]
    px = px.sort_values(["ts_code", "trade_date"], kind="mergesort")

    # 每只票取「当日及之前最后 6 个可得交易日」：停牌股自动用其最近可交易价，不制造缺口
    tails = px.groupby("ts_code", observed=True).tail(6)
    g = tails.groupby("ts_code", observed=True)["px"]
    r5 = (g.last() / g.first() - 1.0).rename("ret5").reset_index()
    r5 = r5[r5["ts_code"].isin(codes)]

    lead = lead[["board_id", "ts_code"]].drop_duplicates()
    merged = lead.merge(r5, on="ts_code", how="left")
    out = merged.groupby("board_id", observed=True).agg(
        leader_ret5=("ret5", "median"), leader_n=("ret5", "count")
    ).reset_index()
    return out


def load_features(day: str) -> pd.DataFrame:
    """装配当日全部板块的判定输入（每板块一行）。"""
    trend = read_dataset("board_trend", "research", end=day, date_col="trade_date")
    if trend.empty:
        return pd.DataFrame()
    t = trend.sort_values(["board_id", "trade_date"], kind="mergesort").copy()
    for c in ("close", "ma20", "ma60", "ret20"):
        t[c] = pd.to_numeric(t[c], errors="coerce")
    g = t.groupby("board_id", observed=True)
    t["ma20_5ago"] = g["ma20"].shift(5)
    t["close_20max"] = g["close"].transform(lambda s: s.rolling(20, min_periods=5).max())
    t["ma60_dev"] = t["close"] / t["ma60"] - 1.0
    t["ret20_pct"] = g["ret20"].transform(_expanding_pct)
    t["ma60_dev_pct"] = g["ma60_dev"].transform(_expanding_pct)

    cal = sorted(t["trade_date"].astype(str).unique())
    cur = t[t["trade_date"] == day].copy()
    if "name" in cur.columns and "board_name" not in cur.columns:
        cur = cur.rename(columns={"name": "board_name"})

    # caliber / level 必须用榜单口径（csi_exact / sw_upper_bound），不能用 board_trend 的短名
    # （'csi' / 'sw'）——两套词表混用会让前端筛选与双口径隔离同时失效
    reg = read_dataset("p8_board_rank", "research", date_col="trade_date")
    if not reg.empty:
        cur = cur.drop(columns=[c for c in ("caliber", "level") if c in cur.columns])
        cur = cur.merge(reg[["board_id", "caliber", "level"]].drop_duplicates("board_id"),
                        on="board_id", how="left")
    if "level" not in cur.columns:
        cur["level"] = None
    if "caliber" not in cur.columns:
        cur["caliber"] = None

    b = read_dataset("board_breadth", "research", end=day, date_col="trade_date")
    if not b.empty:
        b = b.sort_values(["board_id", "trade_date"], kind="mergesort").copy()
        b["above_ma20_ratio"] = pd.to_numeric(b["above_ma20_ratio"], errors="coerce")
        gb = b.groupby("board_id", observed=True)
        b["above_ma20_chg10"] = gb["above_ma20_ratio"].diff(10)
        b["above_ma20_peak20"] = gb["above_ma20_ratio"].transform(
            lambda s: s.rolling(20, min_periods=5).max()
        )
        b["breadth_dd20"] = b["above_ma20_peak20"] - b["above_ma20_ratio"]
        bb = b[b["trade_date"] == day][["board_id", "above_ma20_ratio", "above_ma20_chg10", "breadth_dd20"]]
        cur = cur.merge(bb, on="board_id", how="left")

    dim = read_dataset("board_dimension", "research", start=day, end=day, date_col="trade_date")
    qcols = ["q_pb", "q_ep", "q_dv", "q_amt_share", "q_mf", "q_margin"]
    if not dim.empty:
        d = dim[["board_id", *[c for c in qcols if c in dim.columns]]].copy()
        cur = cur.merge(d, on="board_id", how="left")
    for c in qcols:
        if c not in cur.columns:
            cur[c] = np.nan

    comp = read_dataset("composite", "findings", start=day, end=day, date_col="trade_date")
    if not comp.empty and "composite_pct" in comp.columns:
        cp = comp[["board_id", "composite_pct"]].copy()
        cp["strength_pct"] = pd.to_numeric(cp["composite_pct"], errors="coerce") * 100.0
        cur = cur.merge(cp[["board_id", "strength_pct"]], on="board_id", how="left")
    if "strength_pct" not in cur.columns:
        cur["strength_pct"] = np.nan

    lr = _leader_ret5(day, cal)
    cur = cur.merge(lr, on="board_id", how="left")

    # W-buffer 区间（只做展示，不改规则）
    from .rules import latest_period, pool_status

    lp = latest_period(day)
    held = set(lp.get("holdings") or [])
    cur["in_pool"] = cur["board_id"].isin(held)
    try:
        ps = pool_status(cur, day)
        cur["pool_zone"] = ps["zone_status"]
        cur["pool_rank"] = ps["pool_rank"]
        cur["weeks_in_pool"] = ps["weeks_in_pool"]
        cur["in_pool"] = ps["in_pool"]
    except Exception as exc:  # noqa: BLE001 - 缺少 composite 时降级为「非持仓」
        logger.warning("pool_status 失败，降级：%s", exc)
        cur["pool_zone"] = "观望"
        cur["pool_rank"] = np.nan
        cur["weeks_in_pool"] = 0

    # 载体信息：etf_board_map 是 as-of 静态映射（只用于标注可执行性，不用于收益计算）
    emap = read_dataset("etf_board_map", "findings")
    if not emap.empty:
        # etf_board_map 是「每日一份 as-of 快照」；若历史累积了多期，必须只取最新一期，
        # 否则按 board_id 合并会让每个板块变成多行（曾出现过 175 → 350 的翻倍）
        if "as_of_date" in emap.columns:
            emap = emap.sort_values("as_of_date").drop_duplicates("board_id", keep="last")
        else:
            emap = emap.drop_duplicates("board_id", keep="last")
        e = emap[["board_id", "etf_code", "etf_name", "overlap", "status"]].copy()
        e["executable"] = e["status"].fillna("") == "ok"
        cur = cur.merge(e.drop(columns=["status"]), on="board_id", how="left")
    for c in ("etf_code", "etf_name", "overlap"):
        if c not in cur.columns:
            cur[c] = None
    if "executable" not in cur.columns:
        cur["executable"] = False
    cur["executable"] = cur["executable"].fillna(False).astype(bool)

    # 对板指偏离取当日 ETF 榜（与 P8 同源，缺失即留空）
    rank = read_dataset("p8_etf_rank", "research", start=day, end=day, date_col="trade_date")
    if not rank.empty and "board_deviation" in rank.columns:
        dev = rank[["board_id", "board_deviation"]].drop_duplicates("board_id")
        cur = cur.merge(dev, on="board_id", how="left")
    if "board_deviation" not in cur.columns:
        cur["board_deviation"] = np.nan

    smap = style_map()
    cur["style"] = cur["board_id"].map(smap)

    cur["close_over_ma20"] = cur["close"] > cur["ma20"]
    cur["ma20_rising"] = cur["ma20"] > cur["ma20_5ago"]
    cur["near_20d_high"] = cur["close"] >= cur["close_20max"] * (1.0 - THRESHOLDS["near_high_gap"])
    return cur.reset_index(drop=True)


# ---------------------------------------------------------------- 编排
KEEP = [
    "trade_date", "board_id", "board_name", "caliber", "level", "style",
    "zone_label", "zone_subtitle", "opportunity_readiness", "risk_level",
    *OPP_KEYS, *RISK_KEYS,
    "q_pb", "q_ep", "q_dv", "q_amt_share", "q_mf", "q_margin",
    "close", "ma20", "ma60", "ret20", "ma60_dev", "above_ma20_ratio",
    "above_ma20_chg10", "breadth_dd20", "ret20_pct", "ma60_dev_pct", "leader_ret5", "leader_n",
    "pool_zone", "pool_rank", "weeks_in_pool", "in_pool",
    "etf_code", "etf_name", "overlap", "board_deviation", "executable",
    "met_conditions", "missing_conditions", "wait_for_trigger",
]


def compute_cockpit(day: str | None = None, *, persist: bool = True) -> dict[str, Any]:
    day = day or anchor_date()
    if not day:
        return {"status": "no_trend"}
    feat = load_features(day)
    if feat.empty:
        return {"status": "no_features", "trade_date": day}

    rows: list[dict[str, Any]] = []
    for rec in feat.to_dict("records"):
        m = dict(rec)
        ev = evaluate(m)
        txt = humanize(m, ev)
        rows.append({**m, **ev, **txt})
    out = pd.DataFrame(rows)
    out["trade_date"] = day
    out = out[[c for c in KEEP if c in out.columns]]

    # 残缺日不落盘：上游指数没发全时，板块表可能只有十几个板块，
    # 这种快照一旦写进去会被当成「当天的市场状态」，比不写更糟。
    from .rules import MIN_BOARDS_FOR_COMPLETE_DAY

    if persist and len(out) < MIN_BOARDS_FOR_COMPLETE_DAY:
        logger.warning("驾驶舱 %s 只有 %d 个板块，判定为数据未发全，跳过落盘", day, len(out))
        return {"status": "partial_day", "trade_date": day, "rows": int(len(out))}

    summary = out["zone_label"].value_counts().to_dict()
    meta = {
        "status": "ok",
        "trade_date": day,
        "rows": int(len(out)),
        "zone_counts": {z: int(summary.get(z, 0)) for z in ZONE_ORDER},
        "style_counts": out["style"].value_counts().to_dict(),
        "executable": int(out["executable"].sum()),
        "mean_readiness": round(float(out["opportunity_readiness"].mean()), 2),
        "mean_risk": round(float(out["risk_level"].mean()), 2),
    }

    if persist and not out.empty:
        out = out.copy()
        out["source"] = "p8.cockpit"
        out["fetched_at"] = now_utc_iso()
        out["year"] = pd.to_datetime(out["trade_date"]).dt.year
        # 同日重跑要替换而不是追加：先读旧表剔除当日，再整分区替换（防旧列残留）
        try:
            old = read_dataset(DATASET, "research", date_col="trade_date")
        except Exception:  # noqa: BLE001
            old = pd.DataFrame()
        if not old.empty:
            old = old[old["trade_date"].astype(str) != day]
            old = old[[c for c in out.columns if c in old.columns]]
            merged = pd.concat([old, out], ignore_index=True) if not old.empty else out
        else:
            merged = out
        for _y, chunk in merged.groupby("year"):
            replace_year_partition(chunk, "research", DATASET,
                                   pk=("trade_date", "board_id"), source="p8.cockpit")
        logger.info("cockpit snapshot: %s rows=%d", day, len(out))
    return meta


def load_snapshot(day: str | None = None) -> pd.DataFrame:
    df = read_dataset(DATASET, "research", date_col="trade_date")
    if df.empty:
        return df
    if day is None:
        day = str(df["trade_date"].max())
    return df[df["trade_date"].astype(str) == str(day)].copy()


def board_history(
    board_id: str,
    *,
    days: int = 250,
    latest_snapshot: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """计算单个板块在历史窗口内逐日的 5+4 机会度、风险度、状态区与白话解释。

    只读消费 DuckDB 视图（单板块全历史 ~1800 行，耗时约 15ms），先在全历史上算准
    250 日滚动分位与均线偏离，再截取末尾 ``days`` 天，严格 as-of 无未来函数。
    """
    from . import views

    if not views.table_exists("v_board_trend"):
        return []
    t = views.query(
        "SELECT trade_date, close, ma20, ma60, ret20 FROM v_board_trend "
        "WHERE board_id = ? ORDER BY trade_date",
        [board_id],
    )
    if t.empty:
        return []
    t["trade_date"] = t["trade_date"].astype(str)
    for c in ("close", "ma20", "ma60", "ret20"):
        t[c] = pd.to_numeric(t[c], errors="coerce")
    t["ma20_5ago"] = t["ma20"].shift(5)
    t["close_20max"] = t["close"].rolling(20, min_periods=5).max()
    t["ma60_dev"] = t["close"] / t["ma60"] - 1.0
    t["ret20_pct"] = _expanding_pct(t["ret20"])
    t["ma60_dev_pct"] = _expanding_pct(t["ma60_dev"])

    if views.table_exists("v_board_breadth"):
        b = views.query(
            "SELECT trade_date, above_ma20_ratio FROM v_board_breadth "
            "WHERE board_id = ? ORDER BY trade_date",
            [board_id],
        )
        if not b.empty:
            b["trade_date"] = b["trade_date"].astype(str)
            b["above_ma20_ratio"] = pd.to_numeric(b["above_ma20_ratio"], errors="coerce")
            b["above_ma20_chg10"] = b["above_ma20_ratio"].diff(10)
            b["above_ma20_peak20"] = b["above_ma20_ratio"].rolling(20, min_periods=5).max()
            b["breadth_dd20"] = b["above_ma20_peak20"] - b["above_ma20_ratio"]
            t = t.merge(
                b[["trade_date", "above_ma20_ratio", "above_ma20_chg10", "breadth_dd20"]],
                on="trade_date", how="left",
            )

    qcols = ["q_pb", "q_ep", "q_dv", "q_amt_share", "q_mf", "q_margin"]
    if views.table_exists("v_board_dimension"):
        dim = views.query(
            "SELECT trade_date, q_pb, q_ep, q_dv, q_amt_share, q_mf, q_margin "
            "FROM v_board_dimension WHERE board_id = ? ORDER BY trade_date",
            [board_id],
        )
        if not dim.empty:
            dim["trade_date"] = dim["trade_date"].astype(str)
            for c in qcols:
                if c in dim.columns:
                    dim[c] = pd.to_numeric(dim[c], errors="coerce")
            t = t.merge(dim[["trade_date", *[c for c in qcols if c in dim.columns]]], on="trade_date", how="left")
    for c in (*qcols, "above_ma20_ratio", "above_ma20_chg10", "breadth_dd20"):
        if c not in t.columns:
            t[c] = np.nan

    t["in_pool"] = False
    if views.table_exists("v_turnover_periods"):
        tp = views.query(
            "SELECT rebalance_date, selected FROM v_turnover_periods "
            "WHERE \"group\" = 'W-buffer' ORDER BY rebalance_date"
        )
        if not tp.empty:
            tp["rebalance_date"] = tp["rebalance_date"].astype(str)
            tp["held"] = tp["selected"].astype(str).map(
                lambda s: board_id in {x for x in s.split(",") if x}
            )
            merged_tp = pd.merge_asof(
                t[["trade_date"]].assign(_d=pd.to_datetime(t["trade_date"])),
                tp[["rebalance_date", "held"]].assign(_d=pd.to_datetime(tp["rebalance_date"])).sort_values("_d"),
                on="_d", direction="backward",
            )
            t["in_pool"] = merged_tp["held"].eq(True).to_numpy()

    style = style_map().get(board_id)
    t["style"] = style
    t["close_over_ma20"] = t["close"] > t["ma20"]
    t["ma20_rising"] = t["ma20"] > t["ma20_5ago"]
    t["near_20d_high"] = t["close"] >= t["close_20max"] * (1.0 - THRESHOLDS["near_high_gap"])

    sub = t.tail(max(1, int(days))).reset_index(drop=True)
    snap_day = str(latest_snapshot.get("trade_date", "")) if latest_snapshot else ""
    out: list[dict[str, Any]] = []
    for rec in sub.to_dict("records"):
        d = str(rec["trade_date"])
        if snap_day and d == snap_day and latest_snapshot:
            out.append({
                "trade_date": d,
                "zone_label": latest_snapshot.get("zone_label"),
                "zone_subtitle": latest_snapshot.get("zone_subtitle"),
                "opportunity_readiness": latest_snapshot.get("opportunity_readiness"),
                "risk_level": latest_snapshot.get("risk_level"),
                **{k: bool(latest_snapshot.get(k)) for k in OPP_KEYS},
                **{k: bool(latest_snapshot.get(k)) for k in RISK_KEYS},
                "met_conditions": latest_snapshot.get("met_conditions", ""),
                "missing_conditions": latest_snapshot.get("missing_conditions", ""),
                "wait_for_trigger": latest_snapshot.get("wait_for_trigger", ""),
            })
            continue
        ev = evaluate(rec)
        txt = humanize(rec, ev)
        out.append({
            "trade_date": d,
            "zone_label": ev["zone_label"],
            "zone_subtitle": ev["zone_subtitle"],
            "opportunity_readiness": ev["opportunity_readiness"],
            "risk_level": ev["risk_level"],
            **{k: ev[k] for k in OPP_KEYS},
            **{k: ev[k] for k in RISK_KEYS},
            **txt,
        })
    return out
