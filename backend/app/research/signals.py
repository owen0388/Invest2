"""P3 信号面板（Layer 4 的输入，不落盘）。

把 Layer 3 的 ``board_trend`` 与 ``board_breadth`` 拼成「每板块 × 每交易日」的面板，
在面板上计算三类信号（趋势 / 广度 / 趋势+广度组合）与未来超额收益。

三条铁律（P3 指令第 4 节）：

1. **as-of 分位**：分位只用当日及之前的数据。用 ``rolling(250, min_periods=60).rank(pct=True)``
   实现——窗口末位元素的分位天然只依赖窗口内（全部是过去）的观测，不存在未来数据泄漏；
   ``min_periods=60`` 让前 250 个交易日呈「扩张窗口」形态，满足「早期不得全空」的要求。
2. **尾部截断**：``close.shift(-h)`` 在数据末端自然为 NaN，且**不做任何局部收益替代**——
   只有真正满 h 个交易日的窗口才有值。
3. **当期成分**：广度指标本身来自 ``board_breadth``，其成分是逐期权重截面（as-of）；
   本模块不再引入任何「最新成分」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..db.lake import read_dataset
from .boards import BENCHMARKS

logger = get_logger(__name__)

QUANTILE_WINDOW = 250
QUANTILE_MIN_PERIODS = 60
HIGH_Q = 0.80
LOW_Q = 0.20
HORIZONS = (5, 10, 20, 60)

# 板块口径（trend 里是 csi/sw，对外统计统一成成员口径标签）
CALIBER_LABEL = {"csi": "csi_exact", "sw": "sw_upper_bound"}


@dataclass(frozen=True)
class SignalSpec:
    signal_id: str
    label: str
    family: str  # trend / breadth / combo
    column: str  # 面板里的布尔列名
    description: str


SIGNALS: tuple[SignalSpec, ...] = (
    SignalSpec("trend_ma_bull", "均线多头排列", "trend", "sig_ma_bull", "close > ma5 > ma20 > ma60"),
    SignalSpec("trend_ma_bear", "均线空头排列", "trend", "sig_ma_bear", "close < ma5 < ma20 < ma60"),
    SignalSpec("trend_ret20_high", "20日涨幅高档", "trend", "sig_ret20_high", "ret20 处于自身 250 日分位 >= 80%"),
    SignalSpec("trend_ret20_low", "20日涨幅低档", "trend", "sig_ret20_low", "ret20 处于自身 250 日分位 <= 20%"),
    SignalSpec("trend_ret60_high", "60日涨幅高档", "trend", "sig_ret60_high", "ret60 处于自身 250 日分位 >= 80%"),
    SignalSpec("trend_ret60_low", "60日涨幅低档", "trend", "sig_ret60_low", "ret60 处于自身 250 日分位 <= 20%"),
    SignalSpec("breadth_up_high", "上涨家数占比高档", "breadth", "sig_up_high", "up_ratio 250 日分位 >= 80%"),
    SignalSpec("breadth_up_low", "上涨家数占比低档", "breadth", "sig_up_low", "up_ratio 250 日分位 <= 20%"),
    SignalSpec("breadth_nh20_high", "20日新高占比高档", "breadth", "sig_nh20_high", "new_high_20_ratio 250 日分位 >= 80%"),
    SignalSpec("breadth_nh20_low", "20日新高占比低档", "breadth", "sig_nh20_low", "new_high_20_ratio 250 日分位 <= 20%"),
    SignalSpec("breadth_a60_high", "站上60日均线占比高档", "breadth", "sig_a60_high", "above_ma60_ratio 250 日分位 >= 80%"),
    SignalSpec("breadth_a60_low", "站上60日均线占比低档", "breadth", "sig_a60_low", "above_ma60_ratio 250 日分位 <= 20%"),
    SignalSpec("combo_bull_high", "趋势多头+广度高档", "combo", "sig_combo_bull_high", "ma_align=bull 且 above_ma60_ratio 高档"),
    SignalSpec("combo_bear_low", "趋势空头+广度低档", "combo", "sig_combo_bear_low", "ma_align=bear 且 above_ma60_ratio 低档"),
)

SIGNAL_INDEX = {s.signal_id: s for s in SIGNALS}


def _rolling_pct_rank(series: pd.Series) -> pd.Series:
    """过去 250 个交易日（不足则用已有全部，最少 60）的分位，严格 as-of。"""
    return series.rolling(QUANTILE_WINDOW, min_periods=QUANTILE_MIN_PERIODS).rank(pct=True)


def _benchmark_frames() -> dict[str, pd.DataFrame]:
    df = read_dataset("index_daily", "normalized", date_col="trade_date")
    out: dict[str, pd.DataFrame] = {}
    for code in BENCHMARKS:
        sub = df[df["ts_code"] == code][["trade_date", "close"]].copy()
        if sub.empty:
            continue
        sub["close"] = pd.to_numeric(sub["close"], errors="coerce")
        out[code] = sub.dropna().sort_values("trade_date").reset_index(drop=True)
    return out


def build_signal_panel() -> tuple[pd.DataFrame, dict[str, Any]]:
    """返回（面板 DataFrame, 构建元信息）。面板行 = 板块 × 交易日。"""
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")
    if trend.empty or breadth.empty:
        return pd.DataFrame(), {"status": "missing_layer3"}

    trend = trend.copy()
    trend["caliber"] = trend["caliber"].map(CALIBER_LABEL).fillna(trend["caliber"])
    keep_breadth = ["trade_date", "board_id", "up_ratio", "new_high_20_ratio", "above_ma60_ratio",
                    "above_ma20_ratio", "valid_member_count"]
    breadth = breadth[[c for c in keep_breadth if c in breadth.columns]].copy()

    panel = trend.merge(breadth, on=["trade_date", "board_id"], how="left", validate="one_to_one")
    panel = panel.sort_values(["board_id", "trade_date"]).reset_index(drop=True)

    # level 不在两表里（属于板块主数据），从 board_master 补齐；缺失记为 unknown
    from .boards import load_boards

    level_map = {b.board_id: b.level for b in load_boards()}
    panel["level"] = panel["board_id"].map(level_map).fillna("unknown")
    # 已从行业表中移除的指数（如申万 2021 版撤销的 801011 林业Ⅱ）仍会残留在
    # sw_daily 历史里，但不在板块主数据中。它们会产出 level='unknown' 的板块，
    # 让 composite / 榜单出现无法解释的层级，也会干扰按 level 分组的横截面分位。
    # 只清「unknown 且已经停止更新」的标的：新板块在主数据补齐前仍在交易，
    # 不能因为暂时查不到 level 就被丢掉。
    unknown = ~panel["level"].isin(("L1", "L2"))
    if unknown.any():
        last_all = panel["trade_date"].max()
        last_by_board = panel.groupby("board_id", observed=True)["trade_date"].max()
        stale_ids = {
            str(b) for b in panel.loc[unknown, "board_id"].unique()
            if str(last_by_board.get(b, "")) < str(last_all)
        }
        if stale_ids:
            stale_rows = int(panel["board_id"].isin(stale_ids).sum())
            logger.warning("signal panel: 丢弃 %d 行已停更且无层级的板块（%s）",
                           stale_rows, ",".join(sorted(stale_ids)[:5]))
            panel = panel[~panel["board_id"].isin(stale_ids)].reset_index(drop=True)

    # ---- 未来超额收益：先算板块自身远期收益，再减去基准同期收益 ----
    benches = _benchmark_frames()
    for horizon in HORIZONS:
        fwd = panel.groupby("board_id", observed=True)["close"].shift(-horizon)
        panel[f"fwd_ret_{horizon}"] = fwd / panel["close"] - 1.0

    for code in BENCHMARKS:
        tag = code.split(".")[0]
        bench = benches.get(code)
        if bench is None:
            continue
        b = bench.set_index("trade_date")["close"]
        for horizon in HORIZONS:
            bench_fwd = b.shift(-horizon) / b - 1.0
            aligned = panel["trade_date"].map(bench_fwd)
            panel[f"excess_{tag}_{horizon}"] = panel[f"fwd_ret_{horizon}"] - aligned.to_numpy()

    # ---- 信号列 ----
    grouped = panel.groupby("board_id", observed=True)
    panel["q_ret20"] = grouped["ret20"].transform(_rolling_pct_rank)
    panel["q_ret60"] = grouped["ret60"].transform(_rolling_pct_rank)
    panel["q_up"] = grouped["up_ratio"].transform(_rolling_pct_rank)
    panel["q_nh20"] = grouped["new_high_20_ratio"].transform(_rolling_pct_rank)
    panel["q_a60"] = grouped["above_ma60_ratio"].transform(_rolling_pct_rank)

    panel["sig_ma_bull"] = panel["ma_align"].astype(str).eq("bull")
    panel["sig_ma_bear"] = panel["ma_align"].astype(str).eq("bear")
    panel["sig_ret20_high"] = panel["q_ret20"] >= HIGH_Q
    panel["sig_ret20_low"] = panel["q_ret20"] <= LOW_Q
    panel["sig_ret60_high"] = panel["q_ret60"] >= HIGH_Q
    panel["sig_ret60_low"] = panel["q_ret60"] <= LOW_Q
    panel["sig_up_high"] = panel["q_up"] >= HIGH_Q
    panel["sig_up_low"] = panel["q_up"] <= LOW_Q
    panel["sig_nh20_high"] = panel["q_nh20"] >= HIGH_Q
    panel["sig_nh20_low"] = panel["q_nh20"] <= LOW_Q
    panel["sig_a60_high"] = panel["q_a60"] >= HIGH_Q
    panel["sig_a60_low"] = panel["q_a60"] <= LOW_Q
    panel["sig_combo_bull_high"] = panel["sig_ma_bull"] & panel["sig_a60_high"]
    panel["sig_combo_bear_low"] = panel["sig_ma_bear"] & panel["sig_a60_low"]

    # 分位尚未成形时，把信号强制为 False（不把 NaN 当低档）
    q_cols = [c for c in panel.columns if c.startswith("sig_")]
    for col in q_cols:
        panel[col] = panel[col].fillna(False).astype(bool)

    meta = {
        "status": "ok",
        "rows": int(len(panel)),
        "boards": int(panel["board_id"].nunique()),
        "dates": int(panel["trade_date"].nunique()),
        "first_date": str(panel["trade_date"].min()),
        "last_date": str(panel["trade_date"].max()),
        "quantile_window": QUANTILE_WINDOW,
        "quantile_min_periods": QUANTILE_MIN_PERIODS,
        "first_quantile_date": str(
            panel.loc[panel["q_a60"].notna(), "trade_date"].min()
            if panel["q_a60"].notna().any()
            else "unknown"
        ),
        "boards_by_caliber": panel.groupby("caliber")["board_id"].nunique().to_dict(),
    }
    return panel, meta


def forward_excess_columns() -> dict[tuple[str, int], str]:
    """(基准代码标签, 窗口) -> 列名。"""
    return {(code.split(".")[0], h): f"excess_{code.split('.')[0]}_{h}" for code in BENCHMARKS for h in HORIZONS}
