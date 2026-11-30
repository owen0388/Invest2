"""Layer 2 质量门禁单元测试。

门禁的价值在于「宁可拦住，也不让脏数据进湖」，所以每个用例都要证明：
异常数据会让 gate **失败**，正常数据会**通过**。
"""

from __future__ import annotations

import pandas as pd
import pytest

from app.sync.datasets import DATASETS
from app.sync.quality import (
    GateOutcome,
    dataset_continuity,
    run_gates,
)


def _spec(name: str):
    return DATASETS[name]


class TestPkUnique:
    def test_detects_duplicate_rows(self):
        frame = pd.DataFrame(
            {
                "trade_date": ["2020-01-02", "2020-01-02"],
                "ts_code": ["600000.SH", "600000.SH"],
                "close": [10.0, 10.1],
            }
        )
        outcome = run_gates(_spec("stock_daily"), frame)[0]
        assert outcome.name == "pk_unique"
        assert outcome.ok is False
        assert "重复行" in outcome.detail

    def test_passes_on_unique_rows(self):
        frame = pd.DataFrame(
            {
                "trade_date": ["2020-01-02", "2020-01-02"],
                "ts_code": ["600000.SH", "000001.SZ"],
            }
        )
        assert run_gates(_spec("stock_daily"), frame)[0].ok is True

    def test_missing_pk_column_fails(self):
        frame = pd.DataFrame({"close": [1.0]})
        outcome = run_gates(_spec("stock_daily"), frame)[0]
        assert outcome.ok is False
        assert "缺少主键列" in outcome.detail


class TestFinAnnOrder:
    def test_rejects_announcement_before_period_end(self):
        frame = pd.DataFrame(
            {
                "ts_code": ["600000.SH", "600001.SH"],
                "end_date": ["20200331", "20200331"],
                "f_ann_date": ["20200428", "20200301"],  # 第二条早于报告期 → 违规
                "report_type": ["1", "1"],
                "ann_date": ["20200428", "20200301"],
            }
        )
        gates = run_gates(_spec("fin_income"), frame)
        fin_gate = next(g for g in gates if g.name == "fin_ann_order")
        assert fin_gate.ok is False
        assert "f_ann_date < end_date" in fin_gate.detail

    def test_accepts_normal_order(self):
        frame = pd.DataFrame(
            {
                "ts_code": ["600000.SH"],
                "end_date": ["2020-03-31"],
                "f_ann_date": ["2020-04-28"],
                "report_type": ["1"],
                "ann_date": ["2020-04-28"],
            }
        )
        gates = run_gates(_spec("fin_income"), frame)
        assert next(g for g in gates if g.name == "fin_ann_order").ok is True

    def test_blank_dates_are_skipped_not_failed(self):
        frame = pd.DataFrame(
            {
                "ts_code": ["600000.SH", "600002.SH"],
                "end_date": ["2020-03-31", None],
                "f_ann_date": ["2020-04-28", None],
                "report_type": ["1", "1"],
            }
        )
        gates = run_gates(_spec("fin_income"), frame)
        gate = next(g for g in gates if g.name == "fin_ann_order")
        assert gate.ok is True
        assert "空值 1 行" in gate.detail


class TestRowCountJump:
    def test_detects_sharp_drop(self):
        frame = pd.DataFrame({"trade_date": ["2020-01-02"] * 3000, "ts_code": [f"{i}" for i in range(3000)]})
        history = [5200, 5180, 5210, 5195, 5205]
        gate = next(g for g in run_gates(_spec("stock_daily"), frame, history_rows=history) if g.name == "row_count_jump")
        assert gate.ok is False
        assert "骤降" in gate.detail

    def test_upward_jump_is_allowed(self):
        """新股上市导致的行数增长是正常事实，不得拦截。"""
        frame = pd.DataFrame({"trade_date": ["2021-01-04"] * 4400, "ts_code": [f"{i}" for i in range(4400)]})
        history = [3688] * 20
        gate = next(g for g in run_gates(_spec("stock_daily"), frame, history_rows=history) if g.name == "row_count_jump")
        assert gate.ok is True
        assert "仅拦骤降" in gate.detail

    def test_normal_fluctuation_passes(self):
        frame = pd.DataFrame({"trade_date": ["2020-01-02"] * 5200, "ts_code": [f"{i}" for i in range(5200)]})
        history = [5200, 5180, 5210, 5195, 5205]
        gate = next(g for g in run_gates(_spec("stock_daily"), frame, history_rows=history) if g.name == "row_count_jump")
        assert gate.ok is True

    def test_skips_when_history_insufficient(self):
        frame = pd.DataFrame({"trade_date": ["2020-01-02"] * 5000, "ts_code": [f"{i}" for i in range(5000)]})
        gate = next(g for g in run_gates(_spec("stock_daily"), frame, history_rows=[5000]) if g.name == "row_count_jump")
        assert gate.ok is True
        assert "样本不足" in gate.detail


class TestCalendarGate:
    def test_rejects_non_trading_day(self):
        frame = pd.DataFrame({"trade_date": ["2020-01-04"], "ts_code": ["600000.SH"]})
        gates = run_gates(
            _spec("stock_daily"),
            frame,
            calendar=["2020-01-02", "2020-01-03"],
            expected_date="2020-01-04",
        )
        # stock_daily 默认未挂 calendar_gap，这里直接调用内部实现对拍
        from app.sync.quality import _gate_calendar_gap

        outcome = _gate_calendar_gap(_spec("stock_daily"), frame, ["2020-01-02"], "2020-01-04")
        assert outcome.ok is False

    def test_rejects_empty_payload(self):
        from app.sync.quality import _gate_calendar_gap

        outcome = _gate_calendar_gap(_spec("stock_daily"), pd.DataFrame(), ["2020-01-02"], "2020-01-02")
        assert outcome.ok is False
        assert "无数据" in outcome.detail

    def test_dataset_continuity_reports_missing_days(self):
        cal = ["2020-01-02", "2020-01-03", "2020-01-06"]
        outcome = dataset_continuity("stock_daily", cal, ["2020-01-02", "2020-01-06"], "2020-01-01", "2020-01-31")
        assert outcome.ok is False
        assert "缺失 1/3" in outcome.detail

    def test_dataset_continuity_passes(self):
        cal = ["2020-01-02", "2020-01-03"]
        outcome = dataset_continuity("stock_daily", cal, cal, "2020-01-01", "2020-01-31")
        assert outcome.ok is True
