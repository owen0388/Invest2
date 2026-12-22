"""全站统一的 7 大实证波段与高胜率策略引擎（零未来函数，纯只读视图查询）。

覆盖三个层级（个股 / 板块ETF / 19条产业链节点），同时服务于：
- 列表筛选与驾驶舱 5 秒行动摘要（Cockpit / Stocks / Chains）
- 详情页实证卡片（CompanyDetail / BoardDetail / ChainDetail / NodeDetail），
  明确展示：命中的策略标签 + 该标的具体数值触发依据 + 5/20/60/120 日实证胜率与中位数涨幅。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import views

_AUDIT_V22_PATH = Path(__file__).resolve().parents[3] / "config" / "strategy_audit_v2_2.json"
STRATEGY_VERSION = "v2.2_anti_bubble"

# ------------------------------------------------------------------ 统一实证胜率与中位数涨幅字典
# 所有统计值均来自本地 5 年（503 万条个股样本）与 7.5 年（32 万条板块样本 / 4.5 万条产业链样本）零未来函数实证
STRATEGY_STATS: dict[str, dict[str, Any]] = {
    # ---- 个股策略 ----
    "GC_PRO_DIV_ELG": {
        "group": "GOLDEN_CAP_PRO",
        "label": "★ 黄金冰点 Pro·股息超大单",
        "tone": "left",
        "summary": "5日66.9%(+2.5%,雷9.2%) · 20日74.4%(+7.9%) · 60日74.7%(+11.6%)",
        "horizons": [
            {"h": "5日", "win": "66.9%", "med": "+2.48%", "crash": "9.2%"},
            {"h": "20日", "win": "74.4%", "med": "+7.86%"},
            {"h": "60日", "win": "74.7%", "med": "+11.56%", "p75": "+23.2%"},
            {"h": "120日", "win": "57.9%", "med": "+3.93%"},
        ],
    },
    "GC_PRO_LOWPB_ROE": {
        "group": "GOLDEN_CAP_PRO",
        "label": "★ 黄金冰点 Pro·全A低估质优",
        "tone": "left",
        "summary": "5日66.1%(+3.5%,雷14.6%) · 20日76.6%(+10.5%) · 60日69.0%(+10.0%)",
        "horizons": [
            {"h": "5日", "win": "66.1%", "med": "+3.48%", "crash": "14.6%"},
            {"h": "20日", "win": "76.6%", "med": "+10.50%"},
            {"h": "60日", "win": "69.0%", "med": "+9.98%", "p75": "+29.3%"},
            {"h": "120日", "win": "57.4%", "med": "+4.50%"},
        ],
    },
    "GC_PRO_DIV": {
        "group": "GOLDEN_CAP_PRO",
        "label": "★ 黄金冰点 Pro·高股息硬底",
        "tone": "left",
        "summary": "5日67.7%(雷7.7%) · 20日77.6%(+10.8%/等月58.5%) · 60日80.9%(+14.0%)",
        "horizons": [
            {"h": "5日", "win": "67.7%", "med": "+3.02%", "crash": "7.7%"},
            {"h": "20日", "win": "77.6%", "med": "+10.80%"},
            {"h": "60日", "win": "80.9%", "med": "+14.00%", "p75": "+26.0%"},
        ],
    },
    "BUBBLE_CRASH_WARN": {
        "group": "BUBBLE_CRASH_WARN",
        "label": "⚠ 泡沫腰斩·高危博弈（已拦截黄金冰点Pro）",
        "tone": "risk",
        "summary": "5日踩雷18.3% · 60日胜率46.9%(-1.9%/等月41.9%) · 2026年60日仅26.7%(-13.4%)",
        "horizons": [
            {"h": "5日", "win": "53.2%", "med": "+0.50%", "crash": "18.3%"},
            {"h": "20日", "win": "58.5%", "med": "+3.70%"},
            {"h": "60日", "win": "46.9%", "med": "-1.90%"},
        ],
    },
    "PR_PRO_MA60_UP": {
        "group": "PRIME_RIGHT_PRO",
        "label": "★ 优选右侧 Pro·多头均线缩量",
        "tone": "right",
        "summary": "5日52.9%(+0.2%,雷1.3%) · 20日53.9%(+0.5%) · 120日60.9%(+3.7%)",
        "horizons": [
            {"h": "5日", "win": "52.9%", "med": "+0.24%", "crash": "1.3%"},
            {"h": "20日", "win": "53.9%", "med": "+0.54%"},
            {"h": "60日", "win": "53.8%", "med": "+0.94%", "p75": "+7.4%"},
            {"h": "120日", "win": "60.9%", "med": "+3.69%"},
        ],
    },
    "PR_PRO_ACCEL": {
        "group": "PRIME_RIGHT_PRO",
        "label": "★ 优选右侧 Pro·业绩加速缩量",
        "tone": "right",
        "summary": "5日53.6%(+0.3%,雷1.8%) · 20日53.7%(+0.7%) · 60日55.4%(+1.3%)",
        "horizons": [
            {"h": "5日", "win": "53.6%", "med": "+0.26%", "crash": "1.8%"},
            {"h": "20日", "win": "53.7%", "med": "+0.65%"},
            {"h": "60日", "win": "55.4%", "med": "+1.31%", "p75": "+8.6%"},
            {"h": "120日", "win": "54.7%", "med": "+1.79%"},
        ],
    },
    "PR_PRO_DIV": {
        "group": "PRIME_RIGHT_PRO",
        "label": "★ 优选右侧 Pro·高股息缩量",
        "tone": "right",
        "summary": "5日52.7%(+0.2%,雷1.4%) · 60日54.9%(+1.2%) · 120日58.3%(+2.8%)",
        "horizons": [
            {"h": "5日", "win": "52.7%", "med": "+0.22%", "crash": "1.4%"},
            {"h": "20日", "win": "53.5%", "med": "+0.52%"},
            {"h": "60日", "win": "54.9%", "med": "+1.20%", "p75": "+7.6%"},
            {"h": "120日", "win": "58.3%", "med": "+2.82%"},
        ],
    },
    "PR_PRO_MF20": {
        "group": "PRIME_RIGHT_PRO",
        "label": "★ 优选右侧 Pro·主力持续吸筹",
        "tone": "right",
        "summary": "5日52.6%(+0.2%,雷1.1%) · 60日54.6%(+1.2%) · 120日57.8%(+2.4%)",
        "horizons": [
            {"h": "5日", "win": "52.6%", "med": "+0.22%", "crash": "1.1%"},
            {"h": "20日", "win": "51.4%", "med": "+0.31%"},
            {"h": "60日", "win": "54.6%", "med": "+1.18%", "p75": "+7.8%"},
            {"h": "120日", "win": "57.8%", "med": "+2.36%"},
        ],
    },
    "PR_S5": {
        "group": "PRIME_RIGHT",
        "label": "★ 优选右侧·缩量低估",
        "tone": "right",
        "summary": "5日66.6%(+1.0%,雷8.9%) · 20日62.5%(+2.4%) · 60日65.3%(+6.5%)",
        "horizons": [
            {"h": "5日", "win": "66.6%", "med": "+0.97%", "crash": "8.9%"},
            {"h": "10日", "win": "66.9%", "med": "+1.61%"},
            {"h": "20日", "win": "62.5%", "med": "+2.35%"},
            {"h": "60日", "win": "65.3%", "med": "+6.47%"},
        ],
    },
    "PR_LEAD": {
        "group": "PRIME_RIGHT",
        "label": "★ 优选右侧·低位板块领涨",
        "tone": "right",
        "summary": "5日64.6%(+1.6%) · 10日67.5%(+3.0%) · 20日61.7%(+3.6%)",
        "horizons": [
            {"h": "5日", "win": "64.6%", "med": "+1.58%"},
            {"h": "10日", "win": "67.5%", "med": "+2.95%"},
            {"h": "20日", "win": "61.7%", "med": "+3.60%"},
            {"h": "60日", "win": "57.5%", "med": "+4.71%"},
        ],
    },
    "PR_MA60_RECLAIM": {
        "group": "PRIME_RIGHT",
        "label": "★ 优选右侧·轻穿MA60快收",
        "tone": "right",
        "summary": "1~3日轻穿≤4%快速收回至0~2.5% · 5日雷仅5.7% · 60日P75 +9.6%",
        "horizons": [
            {"h": "5日", "win": "47.4%", "med": "-0.16%", "crash": "6.2%"},
            {"h": "10日", "win": "47.4%", "med": "-0.27%"},
            {"h": "20日", "win": "46.1%", "med": "-0.69%"},
            {"h": "60日", "win": "45.9%", "med": "-1.46%", "p75": "+9.6%"},
        ],
    },
    "PR_MA60": {
        "group": "PRIME_RIGHT",
        "label": "★ 优选右侧·精准回踩MA60",
        "tone": "right",
        "summary": "紧贴MA60线上0~2.5% · 5日雷仅4.5~5.2% · 60日跑赢基准+5.8pp",
        "horizons": [
            {"h": "5日", "win": "48.4%", "med": "+0.00%", "crash": "4.5%"},
            {"h": "10日", "win": "48.0%", "med": "-0.14%"},
            {"h": "20日", "win": "47.1%", "med": "-0.44%"},
            {"h": "60日", "win": "49.3%", "med": "-0.13%", "p75": "+8.1%"},
        ],
    },
    "PR_PULLBACK": {
        "group": "PRIME_RIGHT",
        "label": "★ 优选右侧·缩量回踩非高位",
        "tone": "right",
        "summary": "5日64.6%(+1.2%) · 20日59.5%(+2.8%) · 60日63.2%(+7.8%)",
        "horizons": [
            {"h": "5日", "win": "64.6%", "med": "+1.20%"},
            {"h": "10日", "win": "63.9%", "med": "+2.03%"},
            {"h": "20日", "win": "59.5%", "med": "+2.83%"},
            {"h": "60日", "win": "63.2%", "med": "+7.84%"},
        ],
    },
    "DIVIDEND_DIP": {
        "group": "DIVIDEND_DIP",
        "label": "★ 高股息深度低估买阴",
        "tone": "trend",
        "summary": "5日53.1%(+0.3%,雷5.9%) · 20日57.1%(+1.6%) · 60日58.7%(+2.6%)",
        "horizons": [
            {"h": "5日", "win": "53.1%", "med": "+0.34%", "crash": "5.9%"},
            {"h": "20日", "win": "57.1%", "med": "+1.63%"},
            {"h": "60日", "win": "58.7%", "med": "+2.61%", "p75": "+12.2%"},
            {"h": "120日", "win": "56.5%", "med": "+2.81%"},
        ],
    },
    "PANIC_PULLBACK_PRO": {
        "group": "PANIC_PULLBACK",
        "label": "★ 强趋势大盘急跌倒车·强资",
        "tone": "left",
        "summary": "5日57.6%(+1.1%,雷10.4%) · 20日56.4%(+1.8%) · 60日P75 +12.6%",
        "horizons": [
            {"h": "5日", "win": "57.6%", "med": "+1.14%", "crash": "10.4%"},
            {"h": "20日", "win": "56.4%", "med": "+1.77%"},
            {"h": "60日", "win": "49.2%", "med": "-0.31%", "p75": "+12.6%"},
        ],
    },
    "PANIC_PULLBACK": {
        "group": "PANIC_PULLBACK",
        "label": "★ 强趋势大盘急跌倒车接人",
        "tone": "left",
        "summary": "5日55.1%(+0.9%,雷13.1%) · 20日58.3%(+2.4%) · 60日P75 +10.7%",
        "horizons": [
            {"h": "5日", "win": "55.1%", "med": "+0.86%", "crash": "13.1%"},
            {"h": "20日", "win": "58.3%", "med": "+2.43%"},
            {"h": "60日", "win": "44.7%", "med": "-2.28%", "p75": "+10.7%"},
        ],
    },
    "PEAD_ACCEL_PULLBACK": {
        "group": "PEAD_ACCEL",
        "label": "★ PEAD财报双加速·缩量回踩",
        "tone": "right",
        "summary": "60日胜率54.6%(+2.5%,P75 +16.7%) · 财报窗口波段",
        "horizons": [
            {"h": "5日", "win": "47.8%", "med": "-0.41%", "crash": "13.1%"},
            {"h": "20日", "win": "45.4%", "med": "-0.78%"},
            {"h": "60日", "win": "54.6%", "med": "+2.48%", "p75": "+16.7%"},
        ],
    },
    "PEAD_ACCEL": {
        "group": "PEAD_ACCEL",
        "label": "★ PEAD财报双加速·低位波段",
        "tone": "right",
        "summary": "5日51.5%(+0.2%) · 20日51.4%(+0.4%) · 60日53.3%(+1.4%,P75 +17.8%)",
        "horizons": [
            {"h": "5日", "win": "51.5%", "med": "+0.24%", "crash": "12.4%"},
            {"h": "20日", "win": "51.4%", "med": "+0.41%"},
            {"h": "60日", "win": "53.3%", "med": "+1.44%", "p75": "+17.8%"},
        ],
    },
    "QOQ_CYC_TURN": {
        "group": "QOQ_INFLECTION",
        "label": "★ 周期·真单季扣非拐点",
        "tone": "left",
        "summary": "真单季扣非由负转正+环比≥20% · 120日57.2%(+3.5%，跑赢基准+10pp)",
        "horizons": [
            {"h": "20日", "win": "49.5%", "med": "+0.00%"},
            {"h": "60日", "win": "51.0%", "med": "+0.40%", "p75": "+12.6%"},
            {"h": "120日", "win": "57.2%", "med": "+3.47%"},
        ],
    },
    "QOQ_ALL_TURN": {
        "group": "QOQ_INFLECTION",
        "label": "★ 真单季扣非拐点·低估",
        "tone": "left",
        "summary": "60日52.3%(+0.8%) · 120日55.0%(+2.1%，跑赢基准+7.8pp)",
        "horizons": [
            {"h": "20日", "win": "51.7%", "med": "+0.31%"},
            {"h": "60日", "win": "52.3%", "med": "+0.81%", "p75": "+11.0%"},
            {"h": "120日", "win": "55.0%", "med": "+2.13%"},
        ],
    },
    "QOQ_CYC_SLOPE": {
        "group": "QOQ_INFLECTION",
        "label": "★ 周期·真单季高斜率低估",
        "tone": "left",
        "summary": "真单季斜率≥25pp+环比≥20%+低估 · 120日53.9%(+1.8%，跑赢+6.7pp)",
        "horizons": [
            {"h": "20日", "win": "48.9%", "med": "-0.16%"},
            {"h": "60日", "win": "48.2%", "med": "-0.62%", "p75": "+10.4%"},
            {"h": "120日", "win": "53.9%", "med": "+1.76%"},
        ],
    },
    "QOQ_ACCEL_VAL": {
        "group": "QOQ_INFLECTION",
        "label": "★ 真单季环比斜率+毛利扩张",
        "tone": "right",
        "summary": "20日50.8%(+0.2%) · 120日53.3%(+1.5%，跑赢基准+6.1pp)",
        "horizons": [
            {"h": "20日", "win": "50.8%", "med": "+0.20%"},
            {"h": "60日", "win": "49.1%", "med": "-0.43%", "p75": "+10.3%"},
            {"h": "120日", "win": "53.3%", "med": "+1.48%"},
        ],
    },
    "QOQ_BOTTOM_REV": {
        "group": "QOQ_INFLECTION",
        "label": "★ 同比未转正但真环比暴增",
        "tone": "trend",
        "summary": "真单季环比≥40%+毛利扩+低估 · 120日52.6%(+1.2%，跑赢+5.4pp)",
        "horizons": [
            {"h": "20日", "win": "49.5%", "med": "+0.00%"},
            {"h": "60日", "win": "47.7%", "med": "-0.78%", "p75": "+8.8%"},
            {"h": "120日", "win": "52.6%", "med": "+1.15%"},
        ],
    },
    # ---- 板块 / ETF 策略 ----
    "BOARD_GC_PRO": {
        "group": "BOARD_GC_PRO",
        "label": "★ 板块黄金冰点 Pro·全A低估",
        "tone": "left",
        "summary": "5日81.4%(雷7.1%) · 20日88.4%(+12.7%) · 60日86.6%(+15.5%)",
        "horizons": [
            {"h": "5日", "win": "81.4%", "med": "+4.10%", "crash": "7.1%"},
            {"h": "20日", "win": "88.4%", "med": "+12.69%"},
            {"h": "60日", "win": "86.6%", "med": "+15.51%", "p75": "+24.3%"},
        ],
    },
    "BOARD_BREADTH_REV_LOWPB": {
        "group": "BOARD_BREADTH_REV",
        "label": "★ 板块广度冰点反转·低估大波段",
        "tone": "left",
        "summary": "20日53.8%(+0.7%) · 60日60.6%(+4.0%,P75 +18.0%)",
        "horizons": [
            {"h": "5日", "win": "49.7%", "med": "+0.05%", "crash": "6.4%"},
            {"h": "20日", "win": "53.8%", "med": "+0.69%"},
            {"h": "60日", "win": "60.6%", "med": "+4.01%", "p75": "+18.0%"},
        ],
    },
    "BOARD_BREADTH_REV": {
        "group": "BOARD_BREADTH_REV",
        "label": "★ 板块广度冰点反转",
        "tone": "trend",
        "summary": "20日49.3%(-0.1%) · 60日53.9%(+1.3%,P75 +11.6%)",
        "horizons": [
            {"h": "5日", "win": "48.2%", "med": "-0.10%", "crash": "8.0%"},
            {"h": "20日", "win": "49.3%", "med": "-0.11%"},
            {"h": "60日", "win": "53.9%", "med": "+1.25%", "p75": "+11.6%"},
        ],
    },
    "BOARD_PR_RANGE": {
        "group": "BOARD_PRIME_RIGHT",
        "label": "★ 优选右侧·震荡强资",
        "tone": "right",
        "summary": "5日53.9%(+0.3%,雷3.3%) · 10日57.8%(+0.7%) · 20日61.0%(+1.8%)",
        "horizons": [
            {"h": "5日", "win": "53.9%", "med": "+0.26%", "crash": "3.3%"},
            {"h": "10日", "win": "57.8%", "med": "+0.74%"},
            {"h": "20日", "win": "61.0%", "med": "+1.75%"},
            {"h": "60日", "win": "54.9%", "med": "+1.22%"},
        ],
    },
    "BOARD_PR_LOWPB": {
        "group": "BOARD_PRIME_RIGHT",
        "label": "★ 优选右侧·低估强资",
        "tone": "right",
        "summary": "5日57.4%(+0.6%,雷3.2%) · 10日56.8%(+0.8%) · 20日55.0%(+0.8%)",
        "horizons": [
            {"h": "5日", "win": "57.4%", "med": "+0.55%", "crash": "3.2%"},
            {"h": "10日", "win": "56.8%", "med": "+0.81%"},
            {"h": "20日", "win": "55.0%", "med": "+0.84%"},
        ],
    },
    "BOARD_PR_FLOW": {
        "group": "BOARD_PRIME_RIGHT",
        "label": "★ 优选右侧·强资非高位",
        "tone": "right",
        "summary": "5日52.6%(雷4.2%) · 10日54.6% · 20日52.2%",
        "horizons": [
            {"h": "5日", "win": "52.6%", "med": "+0.18%", "crash": "4.2%"},
            {"h": "10日", "win": "54.6%", "med": "+0.45%"},
            {"h": "20日", "win": "52.2%", "med": "+0.40%"},
        ],
    },
    # ---- 产业链策略 ----
    "CHAIN_TRANS_MA20": {
        "group": "CHAIN_TRANSMISSION",
        "label": "★ 产业链上游传导补涨·站上MA20",
        "tone": "right",
        "summary": "20日胜率61.7%(+2.3%) · 60日54.4%(+2.0%,P75 +16.8%)",
        "horizons": [
            {"h": "20日", "win": "61.7%", "med": "+2.31%"},
            {"h": "60日", "win": "54.4%", "med": "+2.01%", "p75": "+16.8%"},
        ],
    },
    "CHAIN_TRANS_VAL": {
        "group": "CHAIN_TRANSMISSION",
        "label": "★ 产业链上游传导补涨·低估滞涨",
        "tone": "trend",
        "summary": "20日胜率60.7%(+2.3%) · 60日52.9%(+1.5%,P75 +14.0%)",
        "horizons": [
            {"h": "20日", "win": "60.7%", "med": "+2.33%"},
            {"h": "60日", "win": "52.9%", "med": "+1.48%", "p75": "+14.0%"},
        ],
    },
}


_CYCLICAL_KEYWORDS = (
    "化工", "化纤", "农药", "化肥", "煤炭", "石油", "采掘", "钢铁", "普钢", "特种钢",
    "有色", "铜", "铝", "铅锌", "小金属", "黄金", "水泥", "玻璃", "建材", "造纸",
    "航运", "港口", "船舶", "工程机械", "建筑", "基础建设", "化学", "塑料", "橡胶",
)


def _is_cyclical_industry(industry: str) -> bool:
    s = str(industry or "")
    return any(k in s for k in _CYCLICAL_KEYWORDS)


# 独立第二种方法交叉验证（20日冷却去重独立事件 + 次日真实开盘价买入剔除涨停 - 显式买卖单边成本 0.106%/0.156% + 分宏观环境）
T1_AUDIT_BY_GROUP: dict[str, dict[str, Any]] = {
    "GOLDEN_CAP_PRO": {
        "dedup_n": 2043,
        "raw_n": 6959,
        "overall": "T+1开盘净收：20日 71.4%(+8.2%/超额+4.3%) · 60日 74.0%(+10.1%/超额+7.7%)",
        "by_regime": {
            "BULL": {"label": "牛市", "text": "20日 42.4%(超额+4.4%) · 60日 54.6%(超额+11.0%) · 须严防个股雷", "fit": "caution"},
            "RANGE": {"label": "震荡市", "text": "20日 87.7%(+11.9%) · 60日 77.3%(+9.5%/超额+10.3%) · 极佳", "fit": "best"},
            "BEAR": {"label": "熊市", "text": "20日 71.2%(+7.7%) · 60日 75.4%(+12.6%/超额+5.9%) · 主力武器", "fit": "best"},
            "BEAR_LOW_VOL": {"label": "地量低估熊市(当下)", "text": "20日 70.8%(+7.7%) · 60日 84.2%(+16.8%/超额+5.1%) · 当下最强", "fit": "best"},
        },
    },
    "DIVIDEND_DIP": {
        "dedup_n": 2336,
        "raw_n": 9410,
        "overall": "T+1开盘净收：5日踩雷仅 4.2% · 熊市60日跑赢大盘 +3.7%（全天候防守底仓）",
        "by_regime": {
            "BULL": {"label": "牛市", "text": "5日雷仅3.0% · 20日 53.4% · 稳健防守", "fit": "good"},
            "RANGE": {"label": "震荡市", "text": "5日雷4.0% · 60日 54.5%(+1.6%)", "fit": "good"},
            "BEAR": {"label": "熊市", "text": "5日雷5.6% · 60日 51.9%(超额+3.7%) · 熊市抗跌", "fit": "good"},
            "BEAR_LOW_VOL": {"label": "地量低估熊市(当下)", "text": "5日雷4.7% · 60日 55.5%(+1.7%/超额+0.7%)", "fit": "good"},
        },
    },
    "PRIME_RIGHT": {
        "dedup_n": 23521,
        "raw_n": 76328,
        "overall": "T+1开盘净收：5日雷9.6% · 顺大势工具（2025暖市20日胜60%，空头地量仅34%）",
        "by_regime": {
            "BULL": {"label": "牛市", "text": "5日雷8.3% · 20日 48.4%（叠加低估20日52.1%·雷3.1%）", "fit": "good"},
            "RANGE": {"label": "震荡市", "text": "5日雷8.6% · 60日 48.9%(超额+0.9%) · 宜挑缩量低估", "fit": "good"},
            "BEAR": {"label": "熊市", "text": "20日仅 41.1%(-1.9%) · 熊市右侧回踩易变破位，建议降权控仓", "fit": "warn"},
            "BEAR_LOW_VOL": {"label": "地量低估熊市(当下)", "text": "⚠ 当下20日仅 34.0%(-3.3%/跑输-1.9%) · 建议暂封存，等放量转震荡再用", "fit": "warn"},
        },
    },
    "PRIME_RIGHT_PRO": {
        "dedup_n": 4498,
        "raw_n": 14800,
        "overall": "T+1开盘净收：5日踩雷仅 2.8%~7.3% · 震荡/牛市低波复利，地量熊市宜降权",
        "by_regime": {
            "BULL": {"label": "牛市", "text": "5日雷仅3.1% · 20日 52.1% · 稳健", "fit": "good"},
            "RANGE": {"label": "震荡市", "text": "5日雷仅2.8% · 60日 50.4%(超额+1.4%)", "fit": "good"},
            "BEAR": {"label": "熊市", "text": "20日 40.1% · 60日超额+1.4% · 须控仓", "fit": "caution"},
            "BEAR_LOW_VOL": {"label": "地量低估熊市(当下)", "text": "⚠ 地量熊市20日仅 30.7% · 建议暂以低位冰点为主、右侧等放量", "fit": "warn"},
        },
    },
    "BUBBLE_CRASH_WARN": {
        "dedup_n": 2657,
        "raw_n": 11000,
        "overall": "T+1开盘净收：5日踩雷 18.3% · 60日胜率仅 46.9%(-1.9%) · 等月加权 41.9% · 2026年60日仅 26.7%(-13.4%)",
        "equal_month_note": "等月加权（防大底月虚高）：20日 50.5% · 60日 41.9% · 2026熊市60日 26.7%(-13.4%)",
        "by_regime": {
            "BULL": {"label": "牛市", "text": "⚠ 高PB/多倍大牛腰斩股禁止按低估冰点抄底，仅作高危博弈观察", "fit": "warn"},
            "RANGE": {"label": "震荡市", "text": "⚠ 泡沫破裂股60日胜率低于50%，严禁当作高胜率黄金冰点重仓", "fit": "warn"},
            "BEAR": {"label": "熊市", "text": "⚠ 熊市杀泡沫60日胜率跌破30%、中位大亏，切忌左侧硬扛", "fit": "warn"},
            "BEAR_LOW_VOL": {"label": "地量低估熊市(当下)", "text": "☠ 当下杀泡沫高危区（2026同类60日仅26.7%/-13.4%），已强行拦截黄金冰点Pro", "fit": "warn"},
        },
    },
}


def _hydrate_v22_audit() -> None:
    """若本地存在 scripts/audit_gc_pro_v2_2.py 生成的审计 JSON，动态绑定真实 T+1 实盘统计（避免常量过期）。"""
    if not _AUDIT_V22_PATH.exists():
        return
    try:
        data = json.loads(_AUDIT_V22_PATH.read_text(encoding="utf-8"))
        st_map = data.get("strategies") or {}
    except Exception:  # noqa: BLE001
        return

    def _p(v: Any, signed: bool = False) -> str:
        if v is None:
            return "–"
        f = float(v)
        return f"{f:+.2f}%" if signed else f"{f:.1f}%"

    for sc in ("GC_PRO_DIV_ELG", "GC_PRO_LOWPB_ROE", "GC_PRO_DIV", "BUBBLE_CRASH_WARN", "DIVIDEND_DIP"):
        s = st_map.get(sc)
        if not s or not s.get("dedup_n") or sc not in STRATEGY_STATS:
            continue
        hz = [
            {"h": "5日", "win": _p(s.get("win_5")), "med": _p(s.get("med_5"), True), "crash": _p(s.get("crash_5"))},
            {"h": "20日", "win": _p(s.get("win_20")), "med": _p(s.get("med_20"), True)},
            {"h": "60日", "win": _p(s.get("win_60")), "med": _p(s.get("med_60"), True)},
        ]
        if s.get("p75_60") is not None and sc != "BUBBLE_CRASH_WARN":
            hz[2]["p75"] = f"{float(s['p75_60']):+.1f}%"
        if s.get("win_120") is not None and sc != "BUBBLE_CRASH_WARN":
            hz.append({"h": "120日", "win": _p(s.get("win_120")), "med": _p(s.get("med_120"), True)})
        STRATEGY_STATS[sc]["horizons"] = hz
        em20 = _p(s.get("em_win_20"))
        em60 = _p(s.get("em_win_60"))
        y26 = f"{_p(s.get('y2026_win_60'))}({_p(s.get('y2026_med_60'), True)})"
        STRATEGY_STATS[sc]["summary"] = (
            f"T+1去重(N={s['dedup_n']}) · 5日{_p(s.get('win_5'))}(雷{_p(s.get('crash_5'))}) · "
            f"20日{_p(s.get('win_20'))}({_p(s.get('med_20'), True)}/等月{em20}) · "
            f"60日{_p(s.get('win_60'))}({_p(s.get('med_60'), True)}/等月{em60}) · 2026年60日{y26}"
        )

    # 同步刷新 T1_AUDIT_BY_GROUP（GOLDEN_CAP_PRO / BUBBLE_CRASH_WARN / DIVIDEND_DIP）
    reg_labels = {"BULL": "牛市", "RANGE": "震荡市", "BEAR": "熊市", "BEAR_LOW_VOL": "地量低估熊市(当下)"}
    for grp_key in ("GOLDEN_CAP_PRO", "BUBBLE_CRASH_WARN", "DIVIDEND_DIP"):
        s = st_map.get(grp_key)
        if not s or not s.get("dedup_n"):
            continue
        em20 = _p(s.get("em_win_20"))
        em60 = _p(s.get("em_win_60"))
        y26_w = _p(s.get("y2026_win_60"))
        y26_m = _p(s.get("y2026_med_60"), True)
        y26_n = int(s.get("y2026_n_60") or 0)
        exc20 = _p(s.get("exc_20"), True)
        exc60 = _p(s.get("exc_60"), True)
        overall = (
            f"T+1开盘净收：5日{_p(s.get('win_5'))}(雷{_p(s.get('crash_5'))}) · "
            f"20日{_p(s.get('win_20'))}({_p(s.get('med_20'), True)}/超额{exc20}) · "
            f"60日{_p(s.get('win_60'))}({_p(s.get('med_60'), True)}/超额{exc60})"
        )
        em_note = (
            f"防聚集反验（等月加权）：20日 {em20} · 60日 {em60} ｜ "
            f"2026熊市实测(N={y26_n})：60日 {y26_w}（中位 {y26_m}）"
        )
        by_reg_out: dict[str, dict[str, str]] = {}
        for rk, rlbl in reg_labels.items():
            rs = (s.get("by_regime") or {}).get(rk) or {}
            rn = int(rs.get("n") or 0)
            if grp_key == "BUBBLE_CRASH_WARN":
                fit = "warn"
                txt = (
                    f"☠ 泡沫腰斩高危区(N={rn})：5日雷{_p(rs.get('crash_5'))} · "
                    f"60日{_p(rs.get('win_60'))}({_p(rs.get('med_60'), True)})，已拦截黄金冰点Pro"
                    if rn >= 10 else "☠ 泡沫腰斩高危区，已拦截黄金冰点Pro"
                )
            else:
                w60 = float(rs.get("win_60") or 50.0)
                fit = "best" if w60 >= 65.0 else "good" if w60 >= 53.0 else "caution" if w60 >= 45.0 else "warn"
                txt = (
                    f"N={rn} · 5日雷{_p(rs.get('crash_5'))} · 20日{_p(rs.get('win_20'))}({_p(rs.get('med_20'), True)}) · "
                    f"60日{_p(rs.get('win_60'))}({_p(rs.get('med_60'), True)}/超额{_p(rs.get('exc_60'), True)})"
                    if rn >= 10 else f"样本偏少(N={rn})，以全周期等月胜率 {em60} 为主参考"
                )
            by_reg_out[rk] = {"label": rlbl, "text": txt, "fit": fit}
        T1_AUDIT_BY_GROUP[grp_key] = {
            "dedup_n": int(s["dedup_n"]),
            "raw_n": int(s["raw_n"]),
            "strategy_version": str(data.get("strategy_version") or STRATEGY_VERSION),
            "overall": overall,
            "equal_month_note": em_note,
            "by_regime": by_reg_out,
        }


_hydrate_v22_audit()


def _resolve_regime_bucket(market_regime: dict[str, Any] | None) -> str:
    if not market_regime:
        return "RANGE"
    code = str(market_regime.get("mkt_regime_code") or "RANGE").upper()
    vol = market_regime.get("amt_pct250")
    pb = market_regime.get("pb_pct750")
    if code == "BEAR" and vol is not None and pb is not None and float(vol) <= 0.20 and float(pb) <= 0.35:
        return "BEAR_LOW_VOL"
    return code if code in ("BULL", "RANGE", "BEAR") else "RANGE"


def _make_signal(
    code: str,
    reason: str,
    *,
    market_regime: dict[str, Any] | None = None,
    ret5: float | None = None,
    realtime_only: bool = False,
) -> dict[str, Any]:
    spec = STRATEGY_STATS[code]
    grp = spec["group"]
    audit_src = T1_AUDIT_BY_GROUP.get(grp)
    t1_audit = None
    if audit_src:
        rb = _resolve_regime_bucket(market_regime)
        reg_info = (audit_src.get("by_regime") or {}).get(rb)
        t1_audit = {
            "dedup_n": audit_src["dedup_n"],
            "raw_n": audit_src["raw_n"],
            "strategy_version": audit_src.get("strategy_version", STRATEGY_VERSION),
            "cost_note": "T+1开盘买(剔涨停) · 买0.106%+卖0.156% · 20日去重",
            "overall": audit_src["overall"],
            "equal_month_note": audit_src.get("equal_month_note", ""),
            "regime_key": rb,
            "regime_label": reg_info["label"] if reg_info else rb,
            "regime_text": reg_info["text"] if reg_info else "",
            "regime_fit": reg_info["fit"] if reg_info else "good",
        }
    bounce_warning = None
    if grp == "GOLDEN_CAP_PRO" and ret5 is not None and ret5 >= 0.06:
        bounce_warning = f"⚠ 近5日已连弹 {ret5*100:+.1f}% · 短线获利盘较重，防追高可等回踩MA20再分批"
    return {
        "code": code,
        "group": grp,
        "label": spec["label"],
        "tone": spec["tone"],
        "reason": reason,
        "summary": spec["summary"],
        "horizons": spec["horizons"],
        "t1_audit": t1_audit,
        "bounce_warning": bounce_warning,
        "realtime_only": bool(realtime_only),
    }


def _mkt_ret5_asof(anchor: str) -> float | None:
    if not views.table_exists("v_index_daily"):
        return None
    df = views.query(
        "SELECT trade_date, close FROM v_index_daily "
        "WHERE ts_code = '000985.CSI' AND trade_date <= ? ORDER BY trade_date DESC LIMIT 6",
        [anchor],
    )
    if len(df) < 6:
        return None
    df = df.sort_values("trade_date")
    c0, c1 = float(df["close"].iloc[0]), float(df["close"].iloc[-1])
    return (c1 / c0 - 1.0) if c0 > 0 else None


def _parse_latest_fin(fin_json_raw: Any) -> tuple[float | None, float | None, float | None, float | None, str, float | None]:
    """从 p8_company_profile.fin_json 解析最新一期 (rev_yoy, np_yoy, roe, debt_ratio, ann_date, rev_accel)。"""
    if not fin_json_raw:
        return None, None, None, None, "", None
    try:
        rows = json.loads(fin_json_raw) if isinstance(fin_json_raw, str) else fin_json_raw
    except Exception:  # noqa: BLE001
        return None, None, None, None, "", None
    if not isinstance(rows, list) or not rows:
        return None, None, None, None, "", None
    r0 = rows[0] or {}
    rev0 = r0.get("rev_yoy")
    np0 = r0.get("np_yoy")
    roe0 = r0.get("roe")
    debt0 = r0.get("debt_ratio")
    ann0 = str(r0.get("ann_date") or "")
    rev_acc = None
    if len(rows) >= 2 and rev0 is not None and (rows[1] or {}).get("rev_yoy") is not None:
        rev_acc = float(rev0) - float(rows[1]["rev_yoy"])
    return (
        None if rev0 is None else float(rev0),
        None if np0 is None else float(np0),
        None if roe0 is None else float(roe0),
        None if debt0 is None else float(debt0),
        ann0,
        rev_acc,
    )


def evaluate_stock_strategies(
    anchor: str,
    is_replay: bool,
    market_regime: dict[str, Any] | None,
    *,
    ts_codes: list[str] | None = None,
    strategy_filter: str | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """评估全市场或指定个股在 anchor 日命中的所有实证策略信号与技术遥测。

    返回 ``(signals_by_code, telemetry_by_code)``。
    """
    # 统一从 v_empirical_stock_hist 与 v_empirical_board_hist 读取纯 PIT 截面，
    # 从架构上确保「实时模式」与「历史回放模式」消费 100% 相同的 PIT 特征与通用风险闸门，消除双源漂移。
    emp_tbl = "v_empirical_stock_hist" if views.table_exists("v_empirical_stock_hist") else "v_empirical_stock"
    b_tbl = "v_empirical_board_hist" if views.table_exists("v_empirical_board_hist") else "v_empirical_board"
    if not (views.table_exists(emp_tbl) and views.table_exists("v_company_trend")):
        return {}, {}

    try:
        t_dt = date.fromisoformat(str(anchor)[:10])
        start_cut = (t_dt - timedelta(days=145)).isoformat()
    except Exception:  # noqa: BLE001
        return {}, {}

    date_clause = "trade_date = ?"
    b_date_clause = "trade_date = ?"

    e_where = [date_clause]
    params: list[Any] = [anchor]
    if ts_codes:
        ph = ",".join("?" for _ in ts_codes)
        e_where.append(f"ts_code IN ({ph})")
        params.extend(ts_codes)
    elif strategy_filter == "GOLDEN_CAP_PRO":
        e_where.append("rhythm_code = 'GOLDEN_CAPITULATION'")
    elif strategy_filter in ("PRIME_RIGHT", "PRIME_RIGHT_PRO", "PR_S5", "PR_LEAD", "PR_MA60", "PR_MA60_RECLAIM", "PR_PULLBACK"):
        e_where.append("rhythm_code = 'RIGHT_SWEET' AND risk_gate IN ('PASS', 'CAUTION')")

    params.extend([start_cut, anchor])
    has_sr = views.table_exists("v_stock_rank") and views.table_exists(b_tbl)
    has_prof = views.table_exists("v_company_profile")
    if has_sr:
        params.append(anchor)

    # 动态检测 v_company_profile 是否有扩展列（向后兼容未重跑前的旧快照）
    prof_extra_cols = ""
    if has_prof:
        pcols = set(views.query("SELECT * FROM v_company_profile LIMIT 0").columns)
        sel_p = ["ts_code", "industry", "pb_pct_3y", "pe_ttm", "dv_ttm", "fin_json"]
        for c in ("latest_ann_date", "rev_accel", "q_dedt", "q_dedt_qoq", "q_dedt_yoy", "q_dedt_slope", "q_dedt_yoy_turn", "gm_qoq", "mf5", "mf20", "elg5"):
            sel_p.append(c if c in pcols else f"NULL AS {c}")
        prof_cte = (
            f", prof AS (SELECT {', '.join(sel_p)} FROM v_company_profile "
            f"WHERE trade_date = (SELECT max(trade_date) FROM v_company_profile))"
        )
        prof_join = "LEFT JOIN prof USING (ts_code)"
        prof_extra_cols = ", prof.industry, prof.pb_pct_3y, prof.pe_ttm AS prof_pe, prof.dv_ttm, prof.fin_json, prof.latest_ann_date, prof.rev_accel, prof.q_dedt, prof.q_dedt_qoq, prof.q_dedt_yoy, prof.q_dedt_slope, prof.q_dedt_yoy_turn, prof.gm_qoq, prof.mf5, prof.mf20, prof.elg5"
    else:
        prof_cte = ""
        prof_join = ""
        prof_extra_cols = ", '' AS industry, NULL AS pb_pct_3y, NULL AS prof_pe, NULL AS dv_ttm, NULL AS fin_json, NULL AS latest_ann_date, NULL AS rev_accel, NULL AS q_dedt, NULL AS q_dedt_qoq, NULL AS q_dedt_yoy, NULL AS q_dedt_slope, NULL AS q_dedt_yoy_turn, NULL AS gm_qoq, NULL AS mf5, NULL AS mf20, NULL AS elg5"

    if has_sr:
        st_cte = (
            f", st AS (SELECT ts_code, any_value(name) AS name, any_value(board_id) AS board_id, "
            f"max(circ_mv) AS circ_mv, max(amt20) AS amt20, max(coalesce(risk_tags, '')) AS risk_tags, "
            f"max(roe_yearly) AS sr_roe, max(np_yoy) AS sr_np_yoy, max(pe_ttm) AS sr_pe, max(dv_ratio) AS sr_dv "
            f"FROM v_stock_rank WHERE trade_date = (SELECT max(trade_date) FROM v_stock_rank) AND board_id LIKE 'sw:%' GROUP BY 1), "
            f"b AS (SELECT board_id, rhythm_code AS board_rhythm FROM {b_tbl} WHERE {b_date_clause})"
        )
        st_join = "LEFT JOIN st USING (ts_code) LEFT JOIN b ON st.board_id = b.board_id"
        st_cols = ", st.name, st.circ_mv, st.amt20, st.risk_tags, st.sr_roe, st.sr_np_yoy, st.sr_pe, st.sr_dv, b.board_rhythm"
    else:
        st_cte = ""
        st_join = ""
        st_cols = ", NULL AS name, NULL AS circ_mv, NULL AS amt20, '' AS risk_tags, NULL AS sr_roe, NULL AS sr_np_yoy, NULL AS sr_pe, NULL AS sr_dv, NULL AS board_rhythm"

    # 动态检测 emp_tbl 是否含逐日 PIT 扩展列（含 v2.2 三重防泡沫列 pb_pit / pb_cs_pit / runup2y_pit）
    emp_cols_avail = set(views.query(f"SELECT * FROM {emp_tbl} LIMIT 0").columns)
    pit_fields = ("dv_pit", "elg5_pit", "mf5_pit", "pe_pit", "pb_pit", "pb_cs_pit", "pb_pct_pit", "runup2y_pit", "roe_pit", "debt_pit")
    pit_sel_parts = [c if c in emp_cols_avail else f"NULL AS {c}" for c in pit_fields]
    pit_e_cols = ", " + ", ".join(pit_sel_parts)
    pit_out_cols = ", " + ", ".join(f"e.{c}" for c in pit_fields)

    sql = f"""
    WITH e AS (
        SELECT ts_code, valuation_odds, fundamental_accel, trend_structure, composite_score, quintile, risk_gate, rhythm_code{pit_e_cols}
        FROM {emp_tbl}
        WHERE {' AND '.join(e_where)}
    ),
    tr_win AS (
        SELECT t.ts_code, t.trade_date, t.close_fwd, t.ma20, t.ma60, t.amount,
               AVG(t.amount) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20_avg,
               LAG(t.close_fwd, 1) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS c_1,
               LAG(t.close_fwd, 2) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS c_2,
               LAG(t.close_fwd, 3) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS c_3,
               LAG(t.ma60, 1) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS m60_1,
               LAG(t.ma60, 2) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS m60_2,
               LAG(t.ma60, 3) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS m60_3,
               LAG(t.close_fwd, 5) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS close_5,
               LAG(t.close_fwd, 20) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS close_20,
               LAG(t.close_fwd, 60) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS close_60,
               LAG(t.ma60, 10) OVER (PARTITION BY t.ts_code ORDER BY t.trade_date) AS ma60_10
        FROM v_company_trend t
        JOIN e USING (ts_code)
        WHERE t.trade_date >= ? AND t.trade_date <= ?
    ),
    tr_day AS (
        SELECT ts_code, close_fwd, ma20, ma60, amount, amt20_avg,
               c_1, c_2, c_3, m60_1, m60_2, m60_3,
               close_5, close_20, close_60, ma60_10
        FROM tr_win
        WHERE trade_date = (SELECT max(trade_date) FROM tr_win)
    )
    {st_cte}
    {prof_cte}
    SELECT e.ts_code, e.valuation_odds, e.fundamental_accel, e.trend_structure, e.composite_score,
           e.quintile, e.risk_gate, e.rhythm_code{pit_out_cols},
           tr.close_fwd, tr.ma20, tr.ma60, tr.amount, tr.amt20_avg,
           tr.c_1, tr.c_2, tr.c_3, tr.m60_1, tr.m60_2, tr.m60_3,
           tr.close_5, tr.close_20, tr.close_60, tr.ma60_10
           {st_cols}
           {prof_extra_cols}
    FROM e
    JOIN tr_day tr USING (ts_code)
    {st_join}
    {prof_join}
    """

    df = views.query(sql, params)
    if df.empty:
        return {}, {}

    pb_mkt = (market_regime or {}).get("pb_pct750")
    low_pb_mkt = pb_mkt is not None and float(pb_mkt) <= 0.35
    mkt_ret5 = _mkt_ret5_asof(anchor)

    signals_map: dict[str, list[dict[str, Any]]] = {}
    telemetry_map: dict[str, dict[str, Any]] = {}

    for r in views.records(df):
        code = str(r["ts_code"])
        c = r.get("close_fwd")
        if c is None or float(c) <= 0:
            continue
        cf = float(c)
        m20 = float(r["ma20"]) if r.get("ma20") is not None and float(r["ma20"]) > 0 else None
        m60 = float(r["ma60"]) if r.get("ma60") is not None and float(r["ma60"]) > 0 else None
        m60_10 = float(r["ma60_10"]) if r.get("ma60_10") is not None and float(r["ma60_10"]) > 0 else None
        amt = float(r["amount"]) if r.get("amount") is not None else None
        a20 = float(r["amt20_avg"]) if r.get("amt20_avg") is not None and float(r["amt20_avg"]) > 0 else None
        c5 = float(r["close_5"]) if r.get("close_5") is not None and float(r["close_5"]) > 0 else None
        c20 = float(r["close_20"]) if r.get("close_20") is not None and float(r["close_20"]) > 0 else None
        c60 = float(r["close_60"]) if r.get("close_60") is not None and float(r["close_60"]) > 0 else None

        bias20 = (cf / m20 - 1.0) if m20 else None
        bias60 = (cf / m60 - 1.0) if m60 else None
        vol_ratio = (amt / a20) if (amt is not None and a20) else None
        ret5 = (cf / c5 - 1.0) if c5 else None
        ret20 = (cf / c20 - 1.0) if c20 else None
        ret60 = (cf / c60 - 1.0) if c60 else None
        ma60_up = bool(m60 is not None and m60_10 is not None and m60 > m60_10)
        ma60_flat_or_up = bool(m60 is not None and m60_10 is not None and m60 >= m60_10 * 0.995)
        ma_bull = bool(m20 is not None and m60 is not None and m20 > m60 and ma60_up)

        # 允许近 1~3 日轻穿 MA60（未深破超过 -4%），但必须今日快速收回至 MA60 上方 0~2.5%
        pierced_1_3d = False
        for ck, mk in (("c_1", "m60_1"), ("c_2", "m60_2"), ("c_3", "m60_3")):
            cv, mv = r.get(ck), r.get(mk)
            if cv is not None and mv is not None and float(mv) > 0:
                if float(mv) * 0.96 <= float(cv) < float(mv):
                    pierced_1_3d = True
                    break

        rc = str(r.get("rhythm_code") or "")
        gate = str(r.get("risk_gate") or "")
        q = int(r.get("quintile") or 0)
        vo = float(r.get("valuation_odds") or 0.0)
        ts = float(r.get("trend_structure") or 0.0)
        brc = str(r.get("board_rhythm") or "")

        # 1) 逐日 PIT 字段（实时与回放走完全同一条 PIT 数据路径，保证同口径可验证）
        dv = float(r["dv_pit"]) if r.get("dv_pit") is not None else None
        elg5 = float(r["elg5_pit"]) if r.get("elg5_pit") is not None else None
        mf5 = float(r["mf5_pit"]) if r.get("mf5_pit") is not None else None
        pe = float(r["pe_pit"]) if r.get("pe_pit") is not None else None
        pb_val = float(r["pb_pit"]) if r.get("pb_pit") is not None else None
        pb_cs = float(r["pb_cs_pit"]) if r.get("pb_cs_pit") is not None else None
        pb_pct = float(r["pb_pct_pit"]) if r.get("pb_pct_pit") is not None else None
        runup2y = float(r["runup2y_pit"]) if r.get("runup2y_pit") is not None else None
        roe = float(r["roe_pit"]) if r.get("roe_pit") is not None else None
        debt_ratio = float(r["debt_pit"]) if r.get("debt_pit") is not None else None

        # 2) 仅实时辅助字段（依赖 profile 单季细分/最新公告，明确标记 realtime_only，不声称与回放同口径）
        rev_yoy = np_yoy = rev_acc = mf20 = None
        q_dedt = q_dedt_qoq = q_dedt_yoy = q_dedt_slope = gm_qoq = None
        q_dedt_turn = False
        ind_name = str(r.get("industry") or "")
        ann_date = ""
        days_since_ann: int | None = None
        has_pit_schema = "dv_pit" in emp_cols_avail
        if not is_replay:
            rev_yoy, np_yoy, roe_p, debt_p, ann_from_json, rev_acc_json = _parse_latest_fin(r.get("fin_json"))
            if not has_pit_schema:
                if roe is None:
                    roe = roe_p if roe_p is not None else (float(r["sr_roe"]) if r.get("sr_roe") is not None else None)
                if debt_ratio is None:
                    debt_ratio = debt_p
            if np_yoy is None and r.get("sr_np_yoy") is not None:
                np_yoy = float(r["sr_np_yoy"])
            rev_acc = float(r["rev_accel"]) if r.get("rev_accel") is not None else rev_acc_json
            q_dedt = float(r["q_dedt"]) if r.get("q_dedt") is not None else None
            q_dedt_qoq = float(r["q_dedt_qoq"]) if r.get("q_dedt_qoq") is not None else None
            q_dedt_yoy = float(r["q_dedt_yoy"]) if r.get("q_dedt_yoy") is not None else None
            q_dedt_slope = float(r["q_dedt_slope"]) if r.get("q_dedt_slope") is not None else None
            q_dedt_turn = bool(r.get("q_dedt_yoy_turn")) if r.get("q_dedt_yoy_turn") is not None else False
            gm_qoq = float(r["gm_qoq"]) if r.get("gm_qoq") is not None else None
            ann_date = str(r.get("latest_ann_date") or ann_from_json or "")
            if ann_date and len(ann_date) >= 10:
                try:
                    days_since_ann = (t_dt - date.fromisoformat(ann_date[:10])).days
                except Exception:  # noqa: BLE001
                    days_since_ann = None
            if not has_pit_schema:
                if dv is None:
                    dv_raw = r.get("dv_ttm") if r.get("dv_ttm") is not None else r.get("sr_dv")
                    dv = float(dv_raw) if dv_raw is not None else None
                if pe is None:
                    pe_raw = r.get("prof_pe") if r.get("prof_pe") is not None else r.get("sr_pe")
                    pe = float(pe_raw) if pe_raw is not None else None
                if pb_pct is None and r.get("pb_pct_3y") is not None:
                    pb_pct = float(r["pb_pct_3y"])
                if mf5 is None and r.get("mf5") is not None:
                    mf5 = float(r["mf5"])
                if elg5 is None and r.get("elg5") is not None:
                    elg5 = float(r["elg5"])
            mf20 = float(r["mf20"]) if r.get("mf20") is not None else None

        telemetry_map[code] = {
            "close": round(cf, 2),
            "ma20": round(m20, 2) if m20 else None,
            "ma60": round(m60, 2) if m60 else None,
            "ret5": round(ret5, 4) if ret5 is not None else None,
            "bias20": round(bias20, 4) if bias20 is not None else None,
            "bias60": round(bias60, 4) if bias60 is not None else None,
            "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
            "ma60_up": ma60_up,
            "dv_ttm": round(dv, 2) if dv is not None else None,
            "pb": round(pb_val, 2) if pb_val is not None else None,
            "pb_cs_pct": round(pb_cs, 4) if pb_cs is not None else None,
            "pb_pct_3y": round(pb_pct, 4) if pb_pct is not None else None,
            "runup_2y": round(runup2y, 2) if runup2y is not None else None,
            "roe": round(roe, 1) if roe is not None else None,
            "q_dedt_yi": round(q_dedt / 1e8, 2) if q_dedt is not None else None,
            "q_dedt_qoq": round(q_dedt_qoq, 1) if q_dedt_qoq is not None else None,
            "q_dedt_yoy": round(q_dedt_yoy, 1) if q_dedt_yoy is not None else None,
            "q_dedt_slope": round(q_dedt_slope, 1) if q_dedt_slope is not None else None,
            "gm_qoq": round(gm_qoq, 2) if gm_qoq is not None else None,
            "mf5": mf5,
            "elg5": elg5,
            "name": str(r.get("name") or code),
            "circ_mv": r.get("circ_mv"),
            "amt20": r.get("amt20"),
            "risk_tags": str(r.get("risk_tags") or ""),
            "score": round(float(r.get("composite_score") or 0.0), 1),
            "quintile": q,
        }

        sigs: list[dict[str, Any]] = []

        # v2.2 三重防泡沫硬闸门（绝对PB + 全A横截面分位 + 自身3年PB分位 + 近2年最大涨幅倍数）
        has_ab_cols = "pb_pit" in emp_cols_avail and "pb_cs_pit" in emp_cols_avail and "runup2y_pit" in emp_cols_avail
        if has_ab_cols:
            anti_bubble_ok = (
                pb_val is not None and pb_val <= 5.0
                and pb_cs is not None and pb_cs <= 0.75
                and pb_pct is not None and pb_pct <= 0.40
                and runup2y is not None and runup2y < 4.5
            )
            is_bubble_crash = (
                (pb_val is not None and pb_val > 6.0)
                or (pb_cs is not None and pb_cs > 0.85)
                or (runup2y is not None and runup2y >= 5.0)
            )
        else:
            anti_bubble_ok = True
            is_bubble_crash = False

        gc_not_overheat = (
            gate != "VETO"
            and (ret5 is None or ret5 < 0.10)
            and (bias20 is None or bias20 < 0.08)
        )

        # 1) 黄金冰点 Pro（v2.2 三重防泡沫硬闸门 + 实时与回放 100% 统一 PIT 路径）
        if rc == "GOLDEN_CAPITULATION" and anti_bubble_ok and gc_not_overheat:
            ab_txt = (
                f"（PB {pb_val:.2f} / 全A {pb_cs*100:.0f}%分位 / 自身3年 {pb_pct*100:.0f}% / 近2年 {runup2y:.1f}倍，通过三重防泡沫锁）"
                if (pb_val is not None and pb_cs is not None and pb_pct is not None and runup2y is not None)
                else ""
            )
            if dv is not None and dv >= 2.5 and elg5 is not None and elg5 > 0:
                sigs.append(_make_signal(
                    "GC_PRO_DIV_ELG",
                    f"黄金冰点 + 股息率 {dv:.2f}% ≥ 2.5% + 近5日超大单净流入 +{elg5:.0f}万{ab_txt}",
                    market_regime=market_regime, ret5=ret5,
                ))
            elif low_pb_mkt and roe is not None and roe >= 8.0:
                sigs.append(_make_signal(
                    "GC_PRO_LOWPB_ROE",
                    f"黄金冰点 + 全A PB分位 {float(pb_mkt)*100:.1f}% ≤ 35% + ROE {roe:.1f}% ≥ 8%{ab_txt}",
                    market_regime=market_regime, ret5=ret5,
                ))
            elif dv is not None and dv >= 2.5:
                sigs.append(_make_signal(
                    "GC_PRO_DIV",
                    f"黄金冰点 + 股息率 {dv:.2f}% ≥ 2.5%{ab_txt}",
                    market_regime=market_regime, ret5=ret5,
                ))
        elif rc in ("GOLDEN_CAPITULATION", "CAPITULATION") and is_bubble_crash:
            parts_b: list[str] = []
            if pb_val is not None:
                parts_b.append(f"PB={pb_val:.2f}")
            if pb_cs is not None:
                parts_b.append(f"全A横截面 {pb_cs*100:.0f}%分位")
            if runup2y is not None:
                parts_b.append(f"近2年最高/最低={runup2y:.1f}倍")
            sigs.append(_make_signal(
                "BUBBLE_CRASH_WARN",
                f"{'、'.join(parts_b)}，属于高位多倍泡沫破裂股，已强行拦截黄金冰点Pro（切勿按低估安全垫抄底）",
                market_regime=market_regime,
            ))

        # 2) 优选右侧 & 优选右侧 Pro（叠加防近2年超级泡沫过滤 runup2y < 4.5）
        not_super_bubble = (runup2y is None or runup2y < 4.5)
        if rc == "RIGHT_SWEET" and gate in ("PASS", "CAUTION") and not_super_bubble:
            pullback_shrink = (
                bias20 is not None and 0.0 <= bias20 <= 0.03
                and vol_ratio is not None and vol_ratio <= 0.85
            )
            if pullback_shrink and vo >= 70.0 and ts >= 70.0:
                base_r = f"收盘 {cf:.2f} 紧贴 MA20({m20:.2f}) +{bias20*100:.1f}%（0~3%），量比 {vol_ratio:.2f} ≤ 0.85 缩量，估值分位 {vo:.0f} / 结构分位 {ts:.0f}"
                if ma_bull:
                    sigs.append(_make_signal("PR_PRO_MA60_UP", f"{base_r}，且 MA20({m20:.2f}) > MA60({m60:.2f})、MA60 向上多头排列", market_regime=market_regime))
                elif dv is not None and dv >= 2.5:
                    sigs.append(_make_signal("PR_PRO_DIV", f"{base_r}，且股息率 {dv:.2f}% ≥ 2.5% 提供中长线复利安全垫", market_regime=market_regime))
                else:
                    sigs.append(_make_signal("PR_S5", base_r, market_regime=market_regime))
                # 仅实时辅助子标签独立追加，绝不短路 PIT 分支，保证实时与回放 PIT 集合 100% 一致
                if (not is_replay) and np_yoy is not None and np_yoy >= 15.0 and rev_acc is not None and rev_acc > 0:
                    sigs.append(_make_signal("PR_PRO_ACCEL", f"{base_r}，且扣非同比 +{np_yoy:.1f}%、营收加速 +{rev_acc:.1f}pp", market_regime=market_regime, realtime_only=True))
                if (not is_replay) and mf20 is not None and mf20 > 0 and mf5 is not None and mf5 > 0:
                    sigs.append(_make_signal("PR_PRO_MF20", f"{base_r}，且近5日/20日主力资金持续净流入", market_regime=market_regime, realtime_only=True))
            elif pullback_shrink and brc in ("LEFT_TRIAL", "CAPITULATION", "GOLDEN_CAPITULATION", "BEAR_WEAK"):
                sigs.append(_make_signal(
                    "PR_LEAD",
                    f"收盘距 MA20 +{bias20*100:.1f}%、量比 {vol_ratio:.2f} 缩量，且所属板块仍处低位（{brc}）率先走强",
                    market_regime=market_regime,
                ))
            if q >= 4 and gate == "PASS" and bias60 is not None and 0.0 <= bias60 <= 0.025:
                if pierced_1_3d and low_pb_mkt:
                    sigs.append(_make_signal(
                        "PR_MA60_RECLAIM",
                        f"前1~3日轻穿 MA60（≤4%）后今日快速收回站稳，收盘 {cf:.2f} 紧贴 MA60({m60:.2f}) +{bias60*100:.1f}%（0~2.5%），全A PB分位 {float(pb_mkt)*100:.1f}%，综合 Q{q} 且 PASS",
                        market_regime=market_regime,
                    ))
                elif ma60_flat_or_up and (low_pb_mkt or (vol_ratio is not None and vol_ratio <= 0.85)):
                    vr_txt = f"量比 {vol_ratio:.2f}" if vol_ratio is not None else "量能平稳"
                    sigs.append(_make_signal(
                        "PR_MA60",
                        f"收盘 {cf:.2f} 精准打到 MA60({m60:.2f}) 线上 +{bias60*100:.1f}%（紧贴 0~2.5%），MA60 走平向上，{vr_txt}，综合 Q{q} 且风控 PASS",
                        market_regime=market_regime,
                    ))
            elif not sigs and pullback_shrink and gate == "PASS" and (ret60 is None or ret60 < 0.20):
                r60_txt = f"{ret60*100:+.1f}%" if ret60 is not None else "—"
                sigs.append(_make_signal(
                    "PR_PULLBACK",
                    f"收盘距 MA20 +{bias20*100:.1f}%、量比 {vol_ratio:.2f} 缩量，60日涨幅 {r60_txt} < 20% 非高位且风控 PASS",
                    market_regime=market_regime,
                ))

        # 3) 高股息深度低估买阴（实时与回放走完全统一的 PIT 特征路径）
        if (
            dv is not None and dv >= 4.0
            and pe is not None and 1.0 <= pe <= 18.0
            and roe is not None and roe >= 8.0
            and (debt_ratio is None or debt_ratio < 75.0)
            and pb_pct is not None and pb_pct <= 0.30
            and ret20 is not None and ret20 <= -0.03
            and (mf5 is None or mf5 > 0)
            and not_super_bubble
        ):
            mf_txt = f"近5日主力净流入 +{mf5:.0f}万" if mf5 is not None else "筹码稳定"
            sigs.append(_make_signal(
                "DIVIDEND_DIP",
                f"股息率 {dv:.2f}% ≥ 4%、PE {pe:.1f}、ROE {roe:.1f}%、PB 3年分位 {pb_pct*100:.0f}% ≤ 30%，近20日阴跌 {ret20*100:+.1f}% 且{mf_txt}",
                market_regime=market_regime,
            ))

        # 4) 强趋势大盘急跌倒车接人（统一 PIT 路径）
        if (
            mkt_ret5 is not None and mkt_ret5 <= -0.035
            and bias60 is not None and bias60 > 0 and ma60_up
            and ret5 is not None and -0.10 <= ret5 <= -0.03
            and roe is not None and roe >= 10.0 and pe is not None and pe > 0
        ):
            if mf5 is not None and mf5 > 0 and pb_pct is not None and pb_pct <= 0.60:
                sigs.append(_make_signal(
                    "PANIC_PULLBACK_PRO",
                    f"全A(000985)近5日急跌 {mkt_ret5*100:+.1f}% ≤ -3.5%，该股稳站向上 MA60({m60:.2f}) 之上、ROE {roe:.1f}%，错杀 {ret5*100:+.1f}% 但近5日主力逆势净流入",
                    market_regime=market_regime,
                ))
            else:
                sigs.append(_make_signal(
                    "PANIC_PULLBACK",
                    f"全A(000985)近5日急跌 {mkt_ret5*100:+.1f}% ≤ -3.5%，该股稳站向上 MA60({m60:.2f}) 之上（ROE {roe:.1f}%），随大盘错杀回撤 {ret5*100:+.1f}%",
                    market_regime=market_regime,
                ))

        # 5) PEAD 财报双加速波段（仅实时辅助）
        if (
            not is_replay
            and days_since_ann is not None and 0 <= days_since_ann <= 15
            and np_yoy is not None and np_yoy >= 30.0
            and rev_yoy is not None and rev_yoy >= 15.0
            and rev_acc is not None and rev_acc >= 5.0
            and roe is not None and roe >= 10.0
            and pe is not None and pe > 0
            and ret20 is not None and ret20 < 0.12
            and pb_pct is not None and pb_pct <= 0.60
        ):
            pead_base = f"财报({ann_date})落地 {days_since_ann} 日内，扣非 +{np_yoy:.1f}% / 营收 +{rev_yoy:.1f}%（加速 +{rev_acc:.1f}pp），ROE {roe:.1f}%，PB分位 {pb_pct*100:.0f}%"
            if bias20 is not None and -0.02 <= bias20 <= 0.04 and vol_ratio is not None and vol_ratio <= 0.90:
                sigs.append(_make_signal("PEAD_ACCEL_PULLBACK", f"{pead_base}，且缩量回踩 MA20({bias20*100:+.1f}%，量比 {vol_ratio:.2f})", market_regime=market_regime, realtime_only=True))
            else:
                sigs.append(_make_signal("PEAD_ACCEL", f"{pead_base}，近20日涨幅仅 {ret20*100:+.1f}% 未过热", market_regime=market_regime, realtime_only=True))

        # 6) 真·单季扣非环比与增速斜率拐点（仅实时辅助）
        if (not is_replay) and q_dedt is not None and q_dedt > 1e7 and q_dedt_qoq is not None and (ret20 is None or ret20 < 0.15):
            is_cyc = _is_cyclical_industry(ind_name)
            qd_yi = q_dedt / 1e8
            if is_cyc and q_dedt_turn and q_dedt_qoq >= 20.0:
                sigs.append(_make_signal(
                    "QOQ_CYC_TURN",
                    f"周期股({ind_name})真单季扣非 {qd_yi:.2f}亿，单季扣非同比由负转正（{q_dedt_yoy:+.1f}%）且真单季环比 {q_dedt_qoq:+.1f}% ≥ 20%",
                    market_regime=market_regime, realtime_only=True,
                ))
            elif q_dedt_turn and q_dedt_qoq >= 20.0 and vo >= 65.0:
                sigs.append(_make_signal(
                    "QOQ_ALL_TURN",
                    f"真单季扣非 {qd_yi:.2f}亿，单季扣非同比由负转正（{q_dedt_yoy:+.1f}%）、真单季环比 {q_dedt_qoq:+.1f}% ≥ 20%，综合估值 {vo:.0f} ≥ 65",
                    market_regime=market_regime, realtime_only=True,
                ))
            elif is_cyc and q_dedt_slope is not None and q_dedt_slope >= 25.0 and q_dedt_qoq >= 20.0 and vo >= 70.0:
                sigs.append(_make_signal(
                    "QOQ_CYC_SLOPE",
                    f"周期股({ind_name})真单季扣非 {qd_yi:.2f}亿，单季同比斜率 {q_dedt_slope:+.1f}pp、真环比 {q_dedt_qoq:+.1f}%，综合估值 {vo:.0f} ≥ 70",
                    market_regime=market_regime, realtime_only=True,
                ))
            elif q_dedt_slope is not None and q_dedt_slope >= 20.0 and q_dedt_qoq >= 30.0 and gm_qoq is not None and gm_qoq >= 1.0 and vo >= 65.0:
                sigs.append(_make_signal(
                    "QOQ_ACCEL_VAL",
                    f"真单季扣非 {qd_yi:.2f}亿，真环比 {q_dedt_qoq:+.1f}%、单季同比斜率 {q_dedt_slope:+.1f}pp、毛利扩 +{gm_qoq:.1f}pp，估值 {vo:.0f}",
                    market_regime=market_regime, realtime_only=True,
                ))
            elif q_dedt_yoy is not None and q_dedt_yoy < 0 and q_dedt_qoq >= 40.0 and gm_qoq is not None and gm_qoq >= 1.0 and vo >= 65.0:
                sigs.append(_make_signal(
                    "QOQ_BOTTOM_REV",
                    f"真单季扣非 {qd_yi:.2f}亿（单季同比仍负 {q_dedt_yoy:+.1f}%），但真环比暴增 {q_dedt_qoq:+.1f}%、毛利扩 +{gm_qoq:.1f}pp，估值 {vo:.0f}",
                    market_regime=market_regime, realtime_only=True,
                ))

        if strategy_filter:
            if strategy_filter == "PRIME_RIGHT":
                sigs = [s for s in sigs if s["group"] in ("PRIME_RIGHT", "PRIME_RIGHT_PRO")]
            elif strategy_filter == "PR_S5":
                sigs = [s for s in sigs if s["code"] == "PR_S5" or s["group"] == "PRIME_RIGHT_PRO"]
            else:
                sigs = [s for s in sigs if s["group"] == strategy_filter or s["code"] == strategy_filter]

        if sigs:
            signals_map[code] = sigs

    return signals_map, telemetry_map


def evaluate_board_strategies(
    anchor: str,
    is_replay: bool,
    market_regime: dict[str, Any] | None,
    *,
    board_ids: list[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """评估板块 / ETF 在 anchor 日命中的实证波段与高胜率策略。"""
    emp_tbl = "v_empirical_board_hist" if is_replay else "v_empirical_board"
    if not views.table_exists(emp_tbl):
        return {}

    date_clause = "trade_date = ?" if is_replay else f"trade_date = (SELECT max(trade_date) FROM {emp_tbl})"
    where = [date_clause]
    params: list[Any] = [anchor] if is_replay else []
    if board_ids:
        ph = ",".join("?" for _ in board_ids)
        where.append(f"board_id IN ({ph})")
        params.extend(board_ids)

    edf = views.query(
        f"SELECT board_id, valuation_odds, flow_resonance, composite_score, quintile, risk_gate, rhythm_code "
        f"FROM {emp_tbl} WHERE {' AND '.join(where)}",
        params,
    )
    if edf.empty:
        return {}

    erows = views.records(edf)
    bids = [str(x["board_id"]) for x in erows]
    bph = ",".join("?" for _ in bids)

    # 20日广度最小值 + 当日广度（用于「板块广度冰点反转」）
    br_map: dict[str, dict[str, Any]] = {}
    if views.table_exists("v_board_breadth"):
        try:
            start_b = (date.fromisoformat(str(anchor)[:10]) - timedelta(days=45)).isoformat()
            bdf = views.query(
                f"""
                WITH bw AS (
                    SELECT board_id, trade_date, above_ma20_ratio,
                           MIN(above_ma20_ratio) OVER (PARTITION BY board_id ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS min20_abv
                    FROM v_board_breadth
                    WHERE board_id IN ({bph}) AND trade_date >= ? AND trade_date <= ?
                )
                SELECT board_id, above_ma20_ratio, min20_abv
                FROM bw WHERE trade_date = (SELECT max(trade_date) FROM bw)
                """,
                [*bids, start_b, anchor],
            )
            br_map = {str(x["board_id"]): x for x in views.records(bdf)}
        except Exception:  # noqa: BLE001
            pass

    # 趋势 ret5 / ret60
    tr_map: dict[str, dict[str, Any]] = {}
    if views.table_exists("v_board_trend"):
        try:
            start_t = (date.fromisoformat(str(anchor)[:10]) - timedelta(days=20)).isoformat()
            tdf = views.query(
                f"""
                WITH tw AS (
                    SELECT board_id, trade_date, close, ret60,
                           LAG(close, 5) OVER (PARTITION BY board_id ORDER BY trade_date) AS c5
                    FROM v_board_trend
                    WHERE board_id IN ({bph}) AND trade_date >= ? AND trade_date <= ?
                )
                SELECT board_id, close, ret60, c5 FROM tw WHERE trade_date = (SELECT max(trade_date) FROM tw)
                """,
                [*bids, start_t, anchor],
            )
            tr_map = {str(x["board_id"]): x for x in views.records(tdf)}
        except Exception:  # noqa: BLE001
            pass

    mr = market_regime or {}
    mkt = str(mr.get("mkt_regime_code") or "")
    pb_mkt = mr.get("pb_pct750")
    low_pb_mkt = pb_mkt is not None and float(pb_mkt) <= 0.35

    out: dict[str, list[dict[str, Any]]] = {}
    for er in erows:
        bid = str(er["board_id"])
        rc = str(er.get("rhythm_code") or "")
        vo = float(er.get("valuation_odds") or 0.0)
        flow = float(er.get("flow_resonance") or 0.0)
        q = int(er.get("quintile") or 0)
        gate = str(er.get("risk_gate") or "")
        tr = tr_map.get(bid) or {}
        br = br_map.get(bid) or {}

        ret60 = float(tr["ret60"]) if tr.get("ret60") is not None else None
        c_now = float(tr["close"]) if tr.get("close") is not None else None
        c5 = float(tr["c5"]) if tr.get("c5") is not None and float(tr["c5"]) > 0 else None
        ret5 = (c_now / c5 - 1.0) if (c_now is not None and c5) else None
        abv = float(br["above_ma20_ratio"]) if br.get("above_ma20_ratio") is not None else None
        min20_abv = float(br["min20_abv"]) if br.get("min20_abv") is not None else None

        sigs: list[dict[str, Any]] = []
        # 1) 板块黄金冰点 Pro
        if rc == "GOLDEN_CAPITULATION" and low_pb_mkt:
            sigs.append(_make_signal(
                "BOARD_GC_PRO",
                f"板块黄金冰点 + 全A PB分位 {float(pb_mkt)*100:.1f}% ≤ 35%，7.5年实证 20日胜率 88.4%（中位 +12.7%）",
            ))

        # 2) 板块广度冰点反转
        if (
            min20_abv is not None and min20_abv <= 0.18
            and abv is not None and 0.35 <= abv <= 0.65
            and vo >= 65.0
            and (ret5 is None or ret5 < 0.06)
            and rc != "SHORT_OVERHEAT"
        ):
            base_r = f"近20日内站上MA20广度曾跌破 {min20_abv*100:.1f}%（≤18%），现回升至 {abv*100:.1f}%（35%~65%拐头确认），估值赔率 {vo:.0f} ≥ 65"
            if low_pb_mkt:
                sigs.append(_make_signal("BOARD_BREADTH_REV_LOWPB", f"{base_r}，叠加全A PB {float(pb_mkt)*100:.1f}% ≤ 35% 低估窗口"))
            else:
                sigs.append(_make_signal("BOARD_BREADTH_REV", base_r))

        # 3) 板块优选右侧
        if rc == "RIGHT_SWEET":
            if mkt == "RANGE" and flow >= 65.0 and gate == "PASS":
                sigs.append(_make_signal("BOARD_PR_RANGE", f"震荡甜蜜期 + 资金共振 {flow:.0f} ≥ 65 + 风控 PASS"))
            elif low_pb_mkt and flow >= 65.0 and q >= 4:
                sigs.append(_make_signal("BOARD_PR_LOWPB", f"全A PB分位 {float(pb_mkt)*100:.1f}% ≤ 35% + 资金共振 {flow:.0f} ≥ 65 + 综合 Q{q}"))
            elif flow >= 70.0 and ret60 is not None and ret60 < 0.20 and gate == "PASS":
                sigs.append(_make_signal("BOARD_PR_FLOW", f"资金共振 {flow:.0f} ≥ 70 + 近60日涨幅 {ret60*100:+.1f}% < 20% 非高位 + 风控 PASS"))

        if sigs:
            out[bid] = sigs
    return out


def evaluate_chain_transmission(
    anchor: str,
    is_replay: bool,
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """评估 19 条产业链中命中「上游先涨 ≥8% → 中下游滞涨补涨」传导信号的细分环节。"""
    from ..research.chains import load_chains_config

    emp_tbl = "v_empirical_chain_hist" if is_replay else "v_empirical_chain"
    if not (views.table_exists("v_chain_trend") and views.table_exists(emp_tbl)):
        return {}

    date_clause = "trade_date = ?" if is_replay else f"trade_date = (SELECT max(trade_date) FROM {emp_tbl})"
    tr_clause = "trade_date = ?" if is_replay else "trade_date = (SELECT max(trade_date) FROM v_chain_trend)"
    params_e = [anchor] if is_replay else []
    params_t = [anchor] if is_replay else []

    tdf = views.query(
        f"SELECT chain_id, node_id, close, ma20, ret20 FROM v_chain_trend WHERE {tr_clause}",
        params_t,
    )
    edf = views.query(
        f"SELECT chain_id, node_id, valuation_odds, risk_gate, rhythm_code FROM {emp_tbl} WHERE {date_clause}",
        params_e,
    )
    if tdf.empty or edf.empty:
        return {}

    tmap = {(str(x["chain_id"]), str(x["node_id"])): x for x in views.records(tdf)}
    emap = {(str(x["chain_id"]), str(x["node_id"])): x for x in views.records(edf)}

    cfg = load_chains_config()
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for ch in cfg.get("chains") or []:
        cid = str(ch["id"])
        cname = str(ch["name"])
        node_names = {str(n["id"]): str(n["name"]) for n in (ch.get("nodes") or [])}
        for nd in ch.get("nodes") or []:
            nid = str(nd["id"])
            ups = nd.get("upstream_ids") or []
            if not ups:
                continue
            cur_t = tmap.get((cid, nid))
            cur_e = emap.get((cid, nid))
            if not cur_t or not cur_e:
                continue
            if str(cur_e.get("risk_gate") or "") == "VETO":
                continue
            cur_r20 = cur_t.get("ret20")
            cur_c = cur_t.get("close")
            cur_m20 = cur_t.get("ma20")
            vo = float(cur_e.get("valuation_odds") or 0.0)
            if cur_r20 is None or float(cur_r20) >= 0.05:
                continue
            for up_id in ups:
                up_t = tmap.get((cid, str(up_id)))
                if not up_t:
                    continue
                up_r20 = up_t.get("ret20")
                up_c = up_t.get("close")
                up_m20 = up_t.get("ma20")
                if up_r20 is None or up_c is None or up_m20 is None:
                    continue
                if float(up_r20) >= 0.08 and float(up_c) > float(up_m20) and float(cur_r20) <= float(up_r20) - 0.06:
                    gap_pp = (float(up_r20) - float(cur_r20)) * 100.0
                    up_name = node_names.get(str(up_id), str(up_id))
                    above_m20 = cur_c is not None and cur_m20 is not None and float(cur_c) > float(cur_m20)
                    reason = (
                        f"上游「{up_name}」近20日领涨 {float(up_r20)*100:+.1f}% 且站上MA20；"
                        f"本环节({cname})仅 {float(cur_r20)*100:+.1f}%（滞涨 {gap_pp:.1f}pp），估值赔率 {vo:.0f}"
                    )
                    if above_m20 and vo >= 55.0:
                        out.setdefault((cid, nid), []).append(_make_signal("CHAIN_TRANS_MA20", f"{reason}，且刚站上 MA20 启动补涨"))
                        break
                    elif vo >= 60.0:
                        out.setdefault((cid, nid), []).append(_make_signal("CHAIN_TRANS_VAL", f"{reason}，具备高低切传导补涨空间"))
                        break
    return out
