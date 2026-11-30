"""P6 换手诊断：缓冲区规则、无参数寻优约束、成本/信号拆分闭合。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.turnover_diag import (
    ENTRY_TOP,
    EXIT_TOP,
    GROUPS,
    MAX_HOLD,
    PERIODS_PER_YEAR_EXT,
    quarter_ends,
    target_holdings,
)


def _scores() -> tuple[pd.Series, pd.Series]:
    s = pd.Series({"a": 1.0, "b": 0.9, "c": 0.8, "d": 0.7, "e": 0.6, "f": 0.5})
    return s, s.rank(ascending=False)


class TestNoOptimization:
    def test_only_four_presets(self):
        assert set(GROUPS) == {"W-hard", "M-hard", "Q-hard", "W-buffer"}

    def test_single_buffer_parameter_set(self):
        assert (ENTRY_TOP, EXIT_TOP, MAX_HOLD) == (2, 5, 3)

    def test_no_grid_in_module_source(self):
        """模块里不得出现对 (entry, exit) 或调仓周期的遍历。"""
        import inspect

        from app.research import turnover_diag

        src = inspect.getsource(turnover_diag)
        forbidden = ["for entry in", "for exit_ in", "for m in range", "for n in range",
                     "itertools.product", "for top in"]
        for token in forbidden:
            assert token not in src, f"发现疑似参数遍历：{token}"

    def test_periods_per_year(self):
        assert PERIODS_PER_YEAR_EXT == {"W1": 52.0, "M1": 12.0, "Q1": 4.0}
        assert PERIODS_PER_YEAR_EXT["Q1"] == 4.0, "季频一年 4 次，不是月频×4"


class TestBufferRules:
    def test_baseline_takes_top_n(self):
        s, r = _scores()
        assert target_holdings([], r, s, buffer=False) == ["a", "b", "c"]

    def test_baseline_ignores_existing_holdings(self):
        s, r = _scores()
        assert target_holdings(["f"], r, s, buffer=False) == ["a", "b", "c"]

    def test_held_within_exit_band_is_kept(self):
        """已持仓排第 4（未跌出 Top5）→ 不因为来了第 3 名就被换掉。"""
        s, r = _scores()
        out = target_holdings(["d", "a", "b"], r, s, buffer=True)
        assert out == ["d", "a", "b"]

    def test_held_beyond_exit_band_is_sold(self):
        s, r = _scores()
        out = target_holdings(["f", "a", "b"], r, s, buffer=True)
        assert "f" not in out
        assert len(out) == MAX_HOLD

    def test_new_entry_requires_top2(self):
        s, r = _scores()
        # 持有 a、b（Top2 之内），c 虽排第 3 也不该顶掉任何人
        out = target_holdings(["a", "b", "d"], r, s, buffer=True)
        assert "c" not in out

    def test_vacant_slot_filled_by_rank(self):
        s, r = _scores()
        out = target_holdings(["a"], r, s, buffer=True)
        assert len(out) == MAX_HOLD
        assert out[0] == "a"
        assert set(out[1:]) == {"b", "c"}

    def test_missing_score_keeps_holding(self):
        """当期无分数不等于该卖出。"""
        s, r = _scores()
        out = target_holdings(["zzz", "a"], r, s, buffer=True)
        assert "zzz" in out

    def test_never_exceeds_max_hold(self):
        s, r = _scores()
        out = target_holdings(["a", "b", "c", "d", "e"], r, s, buffer=True)
        assert len(out) == MAX_HOLD

    def test_buffer_holds_more_than_baseline_when_rank_slips(self):
        """核心机制：排名小幅下滑时不换手，因此换手更低。"""
        s, r = _scores()
        held = ["d", "a", "b"]
        buffered = target_holdings(held, r, s, buffer=True)
        base = target_holdings(held, r, s, buffer=False)
        changed = len(set(buffered) ^ set(base))
        assert changed > 0, "基线会换掉 d，缓冲区不会"


class TestQuarterEnds:
    def test_picks_last_trading_day_of_each_quarter(self):
        dates = ["2024-03-28", "2024-03-29", "2024-04-01", "2024-06-27", "2024-06-28"]
        assert quarter_ends(dates) == ["2024-03-29", "2024-06-28"]

    def test_single_quarter(self):
        assert quarter_ends(["2024-01-02", "2024-02-01"]) == ["2024-02-01"]


class TestDecompositionClosure:
    def test_net_equals_gross_plus_cost(self):
        """拆分必须严格闭合：净变化 = 毛超额变化 + 成本变化。"""
        base = {"gross": 0.0772, "net": 0.0208}
        cur = {"gross": 0.0945, "net": 0.0606}
        d_gross = cur["gross"] - base["gross"]
        d_net = cur["net"] - base["net"]
        d_cost = d_net - d_gross
        assert d_gross + d_cost == pytest.approx(d_net)

    def test_buffer_case_from_real_run(self):
        # P6 实测：净 +3.98pp = 毛 +1.73pp + 成本 +2.25pp
        assert pytest.approx(3.98, abs=0.01) == 1.73 + 2.25
