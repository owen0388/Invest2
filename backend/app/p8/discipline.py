"""展示口径纪律：全看板共用的文案、标签与负面清单字段。

这些常量是「不许在页面里现编」的内容——基准口径声明、价格分工、
成本假设、免责声明，以及禁止出现的语义字段。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from ..db.lake import read_dataset
from ..research.price_audit import PRICE_SETS

# ---------------------------------------------------------------- 标签
BURNED_OOS_START = "2024-07-01"
BURNED_OOS_END = "2026-11-24"
SHADOW_LIVE = "SHADOW_LIVE"
BURNED_OOS = "BURNED_OOS"
# 2026-11-25 起的新数据：既不属于 IS（2020-01~2024-06），也不属于已烧毁区间。
# 它是「影子账本开始累积」的前瞻段，标签必须独立，不能被当成干净的 IS 或 OOS。
LIVE_FORWARD_START = "2026-11-25"
LIVE_FORWARD = "LIVE 前瞻"


def oos_label(day: str | None) -> str:
    """样本标签：BURNED_OOS 区间 / LIVE 前瞻 / 空（IS 段）。

    三种状态必须互斥：把 11-25 之后标成「IS 段」会让人以为那还是样本内；
    标成 BURNED_OOS 又等于说它不可用——两者都不对。
    """
    if not day:
        return ""
    d = str(day)[:10]
    if BURNED_OOS_START <= d <= BURNED_OOS_END:
        return BURNED_OOS
    if d >= LIVE_FORWARD_START:
        return LIVE_FORWARD
    return ""


# ---------------------------------------------------------------- 交接#3 模板
BENCHMARK_DISCLAIMER = (
    "所有超额均对 000300.SH 价格指数计算；个股/ETF 侧为全收益口径，"
    "含约 1.5pp/年分红顺风，板指侧不含；超额数字系统性高估个股/ETF 载体约 1.5pp/年。"
)

DISCLAIMER = (
    "本看板为研究观察工具，候选信号未经干净样本外确认，不构成任何投资建议。"
)

PERCENTILE_HINT = "状态分位（0–100），非预测收益"

COST_ASSUMPTIONS = (
    "板指/ETF 载体：单边 0.10%（含佣金与冲击成本的合并假设）；"
    "个股载体：佣金 + 按流动性分层的滑点（0.05%~0.35%）+ 卖出印花税"
    "（2023-08-28 前 0.1%、之后 0.05%）。分层阈值按「元」设定，"
    "上游成交额（千元）已换算后再套档。"
    "ETF 相对板指没有稳定不变的「固定成本」：2026-11-30 修复幸存者偏差后，"
    "IS 段 ETF 净超额 +2.63pp 对板指 +6.06pp，差 3.43pp/年，"
    "其中 15.35% 的板块-期根本没有可执行 ETF、只能持现金。"
    "此前写的「约 1.1pp/年」已作废——它是用 2026 年存活名单回看历史造成的低估。"
)

SIGNAL_STATUS_NOTE = (
    "W-buffer（周频跟踪 + Top2 进 / Top5 出）是 P6 预注册并锁定的唯一板块节奏；"
    "IS 段净超额 +6.06pp、跑赢等权、熊市转正，但未过随机 P99.2，"
    "定性为候选信号，等待 2027 年起干净样本外确认。"
)

ROLE_NOTE = (
    "角色为 P7 冻结的结构化标签（leader / core / elastic / follow / excluded），"
    "可多标签并存，不是评分。leader 在本框架下毛超额为负，仅作追涨风险提示。"
)

ETF_DEVIATION_NOTE = (
    "「对板指偏离」= ETF 复权日收益与所属板块指数日收益之差的 60 日标准差（年化）。"
    "它不是跟踪误差：ETF 跟踪的是自己的标的指数，与板块口径指数并非同一个，"
    "所以这个数里同时包含成分差异、指数编制差异与折溢价波动。"
    "它的用途是横向比较「这只 ETF 跟板指有多不像」，不能用来判断基金管理水平。"
)

COCKPIT_NOTE = (
    "驾驶舱是透明规则条件提示，不是黑盒预测或自动交易指令。"
    "机会度 = 5 条机会条件通过数 × 20%，风险度 = 4 条红牌触发数 × 25%，"
    "每个数字都能被 9 个可复核的布尔项解释，没有隐藏权重，也没有预测收益。"
    "各状态区的真实胜率与赔率由影子账本自 2026-11-25 起持续累积验证，"
    "样本不足 20 时只报累积进度、不报胜率。"
)

ZONE_RULE_NOTE = (
    "五区判定按固定优先级互斥归类：风险预警（风险度≥50）> "
    "右侧机会（有赔率或筹码条件 + 趋势弱转强 + 广度扩散 + 机会度≥60）> "
    "左侧击球（赔率与筹码同时达标但趋势未转）> 临界观察（机会度≥40 或触发单条红牌）> "
    "趋势持有（W-buffer 持仓且未触发红牌）/ 常态观望。阈值预注册在 "
    "backend/app/p8/cockpit.py::THRESHOLDS，不得为让某个板块进区而调整。"
)

PRICE_DIVISION_NOTE = (
    "三套价格分工自 P7 锁定，全项目不得混用；前端展示价使用动态前复权 v_close_fwd，"
    "与回测使用的后复权口径分离。"
)

# ---------------------------------------------------------------- 价格分工（交接#2）
def price_division() -> list[dict[str, str]]:
    return list(PRICE_SETS)


# ---------------------------------------------------------------- 负面清单
# API 与前端文案里一律不许出现的「建议/评分」语义字段
FORBIDDEN_FIELDS = (
    # P8.5 修订：继续严禁「黑盒预测分 / 交易动作」语义
    "opportunity_score",
    "total_score",
    "predicted_return",
    "auto_buy",
    "auto_sell",
    "recommendation",
    "recommend",
    "buy_signal",
    "sell_signal",
    "rating",
    "target_price",
    "综合评分",
    "建议买入",
    "买入建议",
)

# 明确放行的客观统计与状态字段
ALLOWED_FIELDS = (
    # P8.5 新增放行：透明规则条件度与直白状态区（均可由 9 个布尔项复算）
    "zone_label",
    "zone_subtitle",
    "opportunity_readiness",
    "risk_level",
    "met_conditions",
    "missing_conditions",
    "wait_for_trigger",
    "cond_val_low",
    "cond_crowd_low",
    "cond_trend_turn",
    "cond_breadth_up",
    "cond_flow_ok",
    "flag_crowd_high",
    "flag_accel_high",
    "flag_breadth_div",
    "flag_leader_drop",
    "strength_pct",
    "crowding_pct",
    "valuation_pct",
    "risk_tag",
    "risk_tags",
    "pool_rank",
    "role_tags",
    "zone_status",
    "turn_pct",
    "ep_pct",
    "breadth_pct",
    "trend20_pct",
    "trend60_pct",
    "ep_pct",
    "pb_pct",
    "amt_pct",
    "ret20_pct",
    "elastic_np_pct",
)


VEHICLE_EVIDENCE_NOTE = (
    "IS 段（2020-01~2024-06）净超额对 000300 价格指数；个股 / ETF 为全收益口径，"
    "含约 1.5pp/年分红顺风，板指侧不含。数字取自 P7 载体对比表（"
    "2026-11-30 修复滑点量纲与负现金杠杆后重跑），不在此处手工维护。"
)

_VEHICLE_LABELS = (
    ("board", None, "板块指数"),
    ("etf", None, "映射 ETF"),
    ("stock_core", 3.0, "个股 core N=3"),
    ("stock_elastic", 5.0, "个股 elastic N=5"),
    ("stock_leader", 3.0, "个股 leader N=3"),
)


def vehicle_evidence() -> dict[str, Any]:
    """从 ``p7_vehicle_compare`` 读载体对比的真实数字。

    为什么不在口径页里写死：这些数字会随研究口径修正而变（11-30 那次就整体翻转过）。
    直接读已落盘的表，页面永远和最新一次重跑一致；表缺失时返回 ``unavailable``，
    前端只隐藏该面板，不会拿旧数字顶上。
    """
    try:
        df = read_dataset("p7_vehicle_compare", "findings")
    except Exception as exc:  # noqa: BLE001 - 文件缺失/损坏都不该让口径页 500
        return {"status": "unavailable", "error": str(exc)[:160]}
    if df.empty or "segment" not in df.columns:
        return {"status": "empty"}

    sub = df[df["segment"].astype(str) == "IS"].copy()
    if sub.empty:
        return {"status": "empty_segment"}

    rows: list[dict[str, Any]] = []
    for key, top_n, label in _VEHICLE_LABELS:
        hit = sub[sub["vehicle_key"].astype(str) == key]
        if top_n is not None and "top_n" in hit.columns:
            hit = hit[pd.to_numeric(hit["top_n"], errors="coerce") == top_n]
        if hit.empty:
            continue
        r = hit.iloc[0]
        rows.append(
            {
                "label": label,
                "vehicle_key": key,
                "net_excess_pct": round(float(r["excess_ann"]) * 100, 2),
                "gross_excess_pct": round(float(r["gross_excess_ann"]) * 100, 2),
                "cost_drag_pct": round(float(r["cost_drag_ann"]) * 100, 2),
                "cash_slot_pct": (
                    round(float(r["cash_slot_share"]) * 100, 2)
                    if "cash_slot_share" in hit.columns and not pd.isna(r["cash_slot_share"])
                    else None
                ),
            }
        )

    board = next((x for x in rows if x["vehicle_key"] == "board"), None)
    etf = next((x for x in rows if x["vehicle_key"] == "etf"), None)
    gap = (
        round((board["net_excess_pct"] - etf["net_excess_pct"]) / 100.0, 4)
        if board and etf
        else None
    )
    for x in rows:
        if board and x["label"] != board["label"]:
            x["gap_vs_board_pp"] = round(x["net_excess_pct"] - board["net_excess_pct"], 2)
        else:
            x["gap_vs_board_pp"] = 0.0 if x is board else None

    return {
        "status": "ok",
        "segment": "IS",
        "rows": rows,
        "etf_gap_annual": gap,
        "etf_cash_slot_pct": etf.get("cash_slot_pct") if etf else None,
        "note": VEHICLE_EVIDENCE_NOTE,
    }


def etf_gap_hint() -> float | None:
    """ETF 相对板指的历史实现缺口（年化，含无 ETF 板块持现金的机会成本）。"""
    ev = vehicle_evidence()
    return ev.get("etf_gap_annual") if ev.get("status") == "ok" else None


def methodology_payload() -> dict[str, Any]:
    """``GET /api/methodology`` 的完整返回体。"""
    return {
        "benchmark": {
            "code": "000300.SH",
            "caliber": "价格指数（不含分红）",
            "disclaimer": BENCHMARK_DISCLAIMER,
        },
        "price_division": price_division(),
        "price_division_note": PRICE_DIVISION_NOTE,
        "cost_assumptions": COST_ASSUMPTIONS,
        "vehicle_evidence": vehicle_evidence(),
        "etf_deviation_note": ETF_DEVIATION_NOTE,
        "cockpit_note": COCKPIT_NOTE,
        "zone_rule_note": ZONE_RULE_NOTE,
        "signal": SIGNAL_STATUS_NOTE,
        "roles": ROLE_NOTE,
        "labels": {
            "burned_oos_window": [BURNED_OOS_START, BURNED_OOS_END],
            "live_forward_from": LIVE_FORWARD_START,
            "live_forward": LIVE_FORWARD,
            "burned_oos": BURNED_OOS,
            "shadow_live": SHADOW_LIVE,
        },
        "percentile_hint": PERCENTILE_HINT,
        "disclaimer": DISCLAIMER,
        "forbidden_fields": list(FORBIDDEN_FIELDS),
        "allowed_fields": list(ALLOWED_FIELDS),
    }
