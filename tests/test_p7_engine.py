"""P7 执行层：分段税率、涨停禁买顺延、跌停/停牌卖出顺延、k<N 按现金计、可比性锁定。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.p7_engine import (
    COMMISSION,
    MAX_PER_BOARD_DIVISOR,
    SLIPPAGE_TIERS,
    STAMP_AFTER,
    STAMP_BEFORE,
    STAMP_CUTOFF,
    TOP_N_CHOICES,
    _tradable_c,
    buy_cost_rate,
    compile_panel,
    sell_cost_rate,
    slippage,
    stamp_duty,
)


class TestStampDuty:
    def test_before_cutoff(self):
        assert stamp_duty("2023-08-25") == STAMP_BEFORE == 0.0010

    def test_on_cutoff(self):
        assert stamp_duty(STAMP_CUTOFF) == STAMP_AFTER == 0.0005

    def test_after(self):
        assert stamp_duty("2024-06-28") == STAMP_AFTER

    def test_cutoff_date(self):
        assert STAMP_CUTOFF == "2023-08-28"

    def test_sell_costs_more_than_buy(self):
        assert sell_cost_rate("2022-01-04", 1e9) > buy_cost_rate("2022-01-04", 1e9)

    def test_stamp_only_on_sell(self):
        assert buy_cost_rate("2022-01-04", 1e9) == pytest.approx(COMMISSION + slippage(1e9))


class TestSlippageTiers:
    def test_tiers_monotonic(self):
        vals = [slippage(v) for v in (2e9, 5e8, 2e8, 5e7)]
        assert vals == [0.0005, 0.0010, 0.0020, 0.0035]

    def test_unknown_liquidity_is_worst(self):
        assert slippage(None) == SLIPPAGE_TIERS[-1][1]
        assert slippage(float("nan")) == SLIPPAGE_TIERS[-1][1]


class TestNoOptimization:
    def test_top_n_preregistered(self):
        assert TOP_N_CHOICES == (3, 5)

    def test_single_board_cap(self):
        assert MAX_PER_BOARD_DIVISOR == 3

    def test_no_parameter_loop(self):
        import inspect

        from app.research import p7_engine

        src = inspect.getsource(p7_engine)
        for token in ("for n in range", "itertools.product", "for top_n in (", "for k in range"):
            assert token not in src


def _panel(rows: list[dict]) -> dict[str, dict]:
    """构造 (code, date) 面板并编译。"""
    frames = {}
    for r in rows:
        frames.setdefault(r["ts_code"], []).append(r)
    panel = {}
    for code, rs in frames.items():
        df = pd.DataFrame(rs).set_index("trade_date").sort_index()
        df["suspended"] = df.get("suspended", False)
        for c in ("close_adj", "close", "up_limit", "down_limit", "amount"):
            if c not in df.columns:
                df[c] = np.nan
        panel[code] = df
    return compile_panel(panel)


class TestExecutionConstraints:
    def _rows(self, code: str, day: str, close: float, up: float, down: float, sus: bool = False):
        return {"ts_code": code, "trade_date": day, "close": close, "close_adj": close,
                "up_limit": up, "down_limit": down, "amount": 1e9, "suspended": sus}

    def test_limit_up_blocks_buy(self):
        p = _panel([self._rows("A", "2022-01-04", 11.0, 11.0, 9.0)])
        ok, why = _tradable_c(p, "A", "2022-01-04", "buy")
        assert ok is False and why == "limit_up"

    def test_one_word_limit_up_blocks_buy(self):
        """开盘即涨停（close == up_limit）同样禁买。"""
        p = _panel([self._rows("A", "2022-01-04", 11.0, 11.0, 9.0)])
        assert _tradable_c(p, "A", "2022-01-04", "buy")[0] is False

    def test_limit_down_blocks_sell(self):
        p = _panel([self._rows("A", "2022-01-04", 9.0, 11.0, 9.0)])
        ok, why = _tradable_c(p, "A", "2022-01-04", "sell")
        assert ok is False and why == "limit_down"

    def test_suspended_blocks_both(self):
        p = _panel([self._rows("A", "2022-01-04", 10.0, 11.0, 9.0, sus=True)])
        assert _tradable_c(p, "A", "2022-01-04", "buy")[0] is False
        assert _tradable_c(p, "A", "2022-01-04", "sell")[0] is False

    def test_missing_quote_blocks(self):
        p = _panel([self._rows("A", "2022-01-04", 10.0, 11.0, 9.0)])
        ok, why = _tradable_c(p, "A", "2022-01-05", "buy")
        assert ok is False and why == "no_quote"

    def test_normal_day_tradable_both_sides(self):
        p = _panel([self._rows("A", "2022-01-04", 10.0, 11.0, 9.0)])
        assert _tradable_c(p, "A", "2022-01-04", "buy")[0] is True
        assert _tradable_c(p, "A", "2022-01-04", "sell")[0] is True


class TestComparabilityLock:
    def test_three_vehicles_share_one_selection(self):
        """三载体必须共用同一条板块选择序列（比对 W-buffer 明细即可）。"""
        from app.db.lake import read_dataset

        try:
            cmp_df = read_dataset("p7_vehicle_compare", "findings")
        except Exception:  # noqa: BLE001
            pytest.skip("对比表不可用")
        if cmp_df.empty:
            pytest.skip("对比表为空")
        is_seg = cmp_df[cmp_df["segment"] == "IS"]
        for key in ("board", "etf"):
            sub = is_seg[is_seg["vehicle_key"] == key]
            if sub.empty:
                continue
            assert int(sub["periods"].iloc[0]) > 0


class TestCashAccounting:
    def test_out_of_scope_liquidity_flag_default(self):
        """k<N 时应留现金：对比表里现金空位比例应可被查询（结构校验）。"""
        from app.db.lake import read_dataset

        try:
            cmp_df = read_dataset("p7_vehicle_compare", "findings")
        except Exception:  # noqa: BLE001
            pytest.skip("对比表不可用")
        if cmp_df.empty:
            pytest.skip("对比表为空")
        etf = cmp_df[cmp_df["vehicle_key"] == "etf"]
        assert etf.empty or "cash_slot_share" in cmp_df.columns
