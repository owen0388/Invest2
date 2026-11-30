"""P5 维度层：估值稳健口径、覆盖率下限、分位窗口、单位换算。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.dimensions import (
    QUANTILE_MAP,
    QIAN_TO_WAN,
    WAN_TO_YUAN,
    _aggregate,
    _attach_quantiles,
)
from app.research.signals import QUANTILE_MIN_PERIODS, QUANTILE_WINDOW


def _merged(rows: list[dict]) -> pd.DataFrame:
    """构造个股级截面：与真实聚合输入同列。"""
    base = pd.DataFrame(rows)
    for col in ("pb", "pe_ttm", "dv_ratio", "turnover_rate", "amount",
                "net_mf_amount", "rzye", "circ_mv", "ratio"):
        if col not in base.columns:
            base[col] = np.nan
    return base


def _one_board(**overrides) -> pd.DataFrame:
    rows = [
        {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "000001.SZ",
         "pb": 1.0, "pe_ttm": 10.0, "dv_ratio": 3.0, "turnover_rate": 2.0,
         "amount": 1000.0, "circ_mv": 100.0, "net_mf_amount": 50.0, "rzye": 1e7, "ratio": 1.5},
        {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "000002.SZ",
         "pb": 3.0, "pe_ttm": 30.0, "dv_ratio": 1.0, "turnover_rate": 4.0,
         "amount": 2000.0, "circ_mv": 200.0, "net_mf_amount": 100.0, "rzye": 2e7, "ratio": 2.5},
        {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "000003.SZ",
         "pb": 2.0, "pe_ttm": 20.0, "dv_ratio": 2.0, "turnover_rate": 3.0,
         "amount": 3000.0, "circ_mv": 300.0, "net_mf_amount": 150.0, "rzye": 3e7, "ratio": 2.0},
    ]
    df = pd.DataFrame(rows)
    for k, v in overrides.items():
        df[k] = v
    return df


class TestValuationRobustness:
    def test_pb_median_uses_positive_only(self):
        df = _one_board()
        df.loc[0, "pb"] = -5.0  # 负净资产：PB 无意义
        out = _aggregate(df)
        # 只剩 3.0 与 2.0 参与中位数
        assert out["pb_med"].iloc[0] == pytest.approx(2.5)

    def test_ep_uses_pe_ttm_positive_only(self):
        df = _one_board()
        df.loc[0, "pe_ttm"] = -8.0   # 亏损股
        df.loc[1, "pe_ttm"] = np.nan  # 无 PE
        out = _aggregate(df)
        # 只有 000003 的 pe=20 可用 -> ep = 0.05
        assert out["ep_med"].iloc[0] == pytest.approx(0.05)

    def test_pe_med_raw_keeps_unfiltered(self):
        """pe_med_raw 是未过滤口径，只用于跳变对照，必须保留原始中位数。"""
        df = _one_board()
        df.loc[0, "pe_ttm"] = 9000.0  # 微利股：几千倍
        out = _aggregate(df)
        # 未过滤中位数 = median(9000, 30, 20) = 30
        assert out["pe_med_raw"].iloc[0] == pytest.approx(30.0)
        # 稳健口径 ep 被压向 0，不会被 9000 拉爆
        assert out["ep_med"].iloc[0] < 0.05

    def test_ep_is_robust_where_pe_is_not(self):
        """核心对比：同一截面下 pe 中位数易被极端值带偏，ep 中位数稳定。"""
        df = _one_board()
        df.loc[0, "pe_ttm"] = 5000.0
        out = _aggregate(df)
        pe_shift = abs(out["pe_med_raw"].iloc[0] - 20.0)   # 相对「正常」截面的偏移
        ep_shift = abs(out["ep_med"].iloc[0] - 0.05)
        assert pe_shift > 5.0
        assert ep_shift < 0.02

    def test_dv_filters_non_positive(self):
        df = _one_board()
        df["dv_ratio"] = [0.0, 2.0, 4.0]
        out = _aggregate(df)
        assert out["dv_med"].iloc[0] == pytest.approx(3.0)


class TestUnits:
    def test_mf_intensity_converts_qian_to_wan(self):
        df = _one_board()
        out = _aggregate(df)
        # amount 千元求和 = 6000 -> 600 万元；净流入 300 万元 -> 0.5
        assert out["mf_intensity"].iloc[0] == pytest.approx(300.0 / 600.0)

    def test_margin_ratio_converts_wan_to_yuan(self):
        df = _one_board()
        out = _aggregate(df)
        assert out["margin_ratio"].iloc[0] == pytest.approx(6e7 / (600.0 * WAN_TO_YUAN))

    def test_constant_is_ten(self):
        assert QIAN_TO_WAN == 10.0


class TestCoverage:
    def test_low_coverage_blanks_dimension(self):
        """10 只票只有 1 只有 PE -> 覆盖率 10% < 30%，不得用单票代表板块。"""
        rows = []
        for i in range(10):
            rows.append({"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": f"{i:06d}.SZ",
                         "pb": 1.0, "pe_ttm": 10.0 if i == 0 else np.nan, "dv_ratio": 2.0,
                         "turnover_rate": 1.0, "amount": 100.0, "circ_mv": 10.0})
        out = _aggregate(_merged(rows))
        assert pd.isna(out["ep_med"].iloc[0])
        assert out["ep_coverage"].iloc[0] == pytest.approx(0.1)

    def test_full_coverage_keeps_dimension(self):
        out = _aggregate(_one_board())
        assert out["ep_coverage"].iloc[0] == pytest.approx(1.0)
        assert pd.notna(out["ep_med"].iloc[0])


class TestQuantiles:
    def test_quantile_uses_250_60(self):
        assert QUANTILE_WINDOW == 250
        assert QUANTILE_MIN_PERIODS == 60

    def test_quantile_starts_after_min_periods(self):
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=100)]
        df = pd.DataFrame({
            "trade_date": dates,
            "board_id": "csi:X",
            "pb_med": np.arange(100, dtype=float),
            "ep_med": np.arange(100, dtype=float),
            "dv_med": np.arange(100, dtype=float),
            "turn_med": np.arange(100, dtype=float),
            "amt_share": np.arange(100, dtype=float),
            "turn_disp": np.arange(100, dtype=float),
            "mf_intensity": np.arange(100, dtype=float),
            "margin_ratio": np.arange(100, dtype=float),
            "hk_ratio": np.arange(100, dtype=float),
        })
        out = _attach_quantiles(df)
        q = out["q_pb"]
        assert q.iloc[: QUANTILE_MIN_PERIODS - 1].isna().all()
        assert q.iloc[QUANTILE_MIN_PERIODS - 1:].notna().all()

    def test_quantile_is_backward_looking(self):
        """改未来值不得影响过去的分位——as-of 的机器可读证明。"""
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=120)]
        base = pd.DataFrame({
            "trade_date": dates, "board_id": "csi:X",
            "pb_med": np.arange(120, dtype=float),
        })
        for col in ("ep_med", "dv_med", "turn_med", "amt_share", "turn_disp",
                    "mf_intensity", "margin_ratio", "hk_ratio"):
            base[col] = np.arange(120, dtype=float)
        a = _attach_quantiles(base.copy())
        b_in = base.copy()
        b_in.loc[len(b_in) - 1, "pb_med"] = 9999.0  # 只改最后一天
        b = _attach_quantiles(b_in)
        assert a["q_pb"].iloc[:-1].equals(b["q_pb"].iloc[:-1])

    def test_all_raw_columns_have_quantile(self):
        for raw, q in QUANTILE_MAP.items():
            assert q.startswith("q_")
            assert raw != q
