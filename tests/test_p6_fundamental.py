"""P6 基本面 PIT：公告日过滤、更正公告取最新版本、晚披露年报不顶替新季报。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.fundamental import (
    COVERAGE_FLOOR,
    FORECAST_WINDOW_DAYS,
    POSITIVE_TYPES,
    RATIO_CLIP,
    _aggregate,
    forecast_events,
    resolve_pit,
)


def _versions(rows: list[tuple[str, str, str, float]]) -> pd.DataFrame:
    """(ts_code, end_date, ann, value) -> 版本表。"""
    df = pd.DataFrame(rows, columns=["ts_code", "end_date", "ann", "rev"])
    return df


class TestPIT:
    def test_unannounced_report_is_invisible(self):
        """t 之前未公告的财报绝不能出现——这就是未来函数。"""
        ver = _versions([
            ("A", "2023-12-31", "2024-04-20", 100.0),
            ("A", "2024-03-31", "2024-04-25", 120.0),
        ])
        grid = pd.DataFrame({"ts_code": ["A", "A"], "trade_date": ["2024-04-19", "2024-04-26"]})
        out = resolve_pit(ver, grid, value_cols=["rev"]).sort_values("trade_date")
        first = out.iloc[0]
        assert pd.isna(first["rev"]), "2024-04-19 时年报与一季报都还没披露，必须为空"
        assert float(out.iloc[1]["rev"]) == 120.0

    def test_correction_uses_latest_version_at_that_time(self):
        """同一 end_date 的更正公告：t 在两版之间看旧版，t 之后看新版。"""
        ver = _versions([
            ("A", "2023-12-31", "2024-04-20", 100.0),
            ("A", "2023-12-31", "2024-06-15", 90.0),   # 更正下调
        ])
        grid = pd.DataFrame({"ts_code": ["A"] * 3,
                             "trade_date": ["2024-05-01", "2024-06-14", "2024-06-20"]})
        out = resolve_pit(ver, grid, value_cols=["rev"]).sort_values("trade_date")
        assert list(out["rev"].astype(float)) == [100.0, 100.0, 90.0]

    def test_late_annual_does_not_displace_newer_quarter(self):
        """年报补发晚于一季报时，最新一期仍是一季报（按 end_date 取最大，不是按 ann）。"""
        ver = _versions([
            ("A", "2024-03-31", "2024-04-25", 120.0),   # 一季报先出
            ("A", "2023-12-31", "2024-05-10", 100.0),   # 年报后补
        ])
        grid = pd.DataFrame({"ts_code": ["A"] * 2, "trade_date": ["2024-05-12", "2024-04-26"]})
        out = resolve_pit(ver, grid, value_cols=["rev"]).sort_values("trade_date")
        assert list(out["rev"].astype(float)) == [120.0, 120.0]

    def test_no_data_before_first_announcement(self):
        ver = _versions([("A", "2023-12-31", "2024-04-20", 100.0)])
        grid = pd.DataFrame({"ts_code": ["A"], "trade_date": ["2020-01-02"]})
        out = resolve_pit(ver, grid, value_cols=["rev"])
        assert pd.isna(out.iloc[0]["rev"])

    def test_multiple_stocks_isolated(self):
        ver = _versions([
            ("A", "2023-12-31", "2024-04-20", 100.0),
            ("B", "2023-12-31", "2024-04-22", 200.0),
        ])
        grid = pd.DataFrame({"ts_code": ["A", "B"], "trade_date": ["2024-04-21", "2024-04-21"]})
        out = resolve_pit(ver, grid, value_cols=["rev"]).sort_values("ts_code")
        assert float(out.iloc[0]["rev"]) == 100.0
        assert pd.isna(out.iloc[1]["rev"]), "B 在 04-21 还没公告"


class TestExtremeValueGuards:
    def _merged(self, rows: list[dict]) -> pd.DataFrame:
        base = pd.DataFrame(rows)
        for col in ("rev_yoy_calc", "np_yoy", "rev_accel", "roe_yearly",
                    "n_cashflow_act", "n_income_attr_p", "fc_pos", "fc_all"):
            if col not in base.columns:
                base[col] = np.nan
        return base

    def test_ocf_only_counts_positive_profit(self):
        """净利润 <= 0 的成员不参与 ocf/np，否则负负得正。"""
        df = self._merged([
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "1",
             "n_cashflow_act": -100.0, "n_income_attr_p": -50.0},
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "2",
             "n_cashflow_act": 100.0, "n_income_attr_p": 100.0},
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "3",
             "n_cashflow_act": 300.0, "n_income_attr_p": 100.0},
        ])
        out = _aggregate(df)
        assert out["ocf_np_ratio_med"].iloc[0] == pytest.approx(2.0)

    def test_ocf_ratio_is_clipped(self):
        df = self._merged([
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "1",
             "n_cashflow_act": 1e9, "n_income_attr_p": 1.0},
        ])
        out = _aggregate(df)
        assert out["ocf_np_ratio_med"].iloc[0] == pytest.approx(RATIO_CLIP)

    def test_forecast_ratio_is_weighted_not_median(self):
        """预告占比必须是 Σ正面/Σ样本，不是个股 0/1 的中位数。"""
        df = self._merged([
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "1", "fc_pos": 1, "fc_all": 1},
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "2", "fc_pos": 0, "fc_all": 0},
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "3", "fc_pos": 0, "fc_all": 0},
        ])
        out = _aggregate(df)
        assert out["forecast_pos_ratio"].iloc[0] == pytest.approx(1.0)

    def test_forecast_nan_when_no_sample(self):
        df = self._merged([
            {"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": "1", "fc_pos": 0, "fc_all": 0},
        ])
        out = _aggregate(df)
        assert pd.isna(out["forecast_pos_ratio"].iloc[0]), "无样本必须 NaN，不能填 0"

    def test_low_coverage_blanks_factor(self):
        rows = []
        for i in range(10):
            rows.append({"trade_date": "2024-06-03", "board_id": "csi:X", "ts_code": str(i),
                         "rev_yoy_calc": 10.0 if i == 0 else np.nan})
        out = _aggregate(self._merged(rows))
        assert pd.isna(out["rev_yoy_med"].iloc[0])
        assert out["rev_yoy_med_coverage"].iloc[0] == pytest.approx(0.1)
        assert COVERAGE_FLOOR == 0.30


class TestForecastEvents:
    def test_positive_types(self):
        assert set(POSITIVE_TYPES) == {"预增", "略增", "扭亏", "续盈"}
        assert FORECAST_WINDOW_DAYS == 90

    def test_events_from_data_if_available(self):
        ev = forecast_events()
        if ev.empty:
            pytest.skip("预告数据不可用")
        assert {"ts_code", "ann_date", "is_positive"} <= set(ev.columns)
        assert ev["is_positive"].dtype == bool
        assert not ev.duplicated(["ts_code", "ann_date"]).any(), "同一票同一日只能一条事件"
