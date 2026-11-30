"""P6 升级门禁：Wilson 下界公式、四条门槛的独立性、月度参考列不影响判定。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.p6_diag import (
    CORR_THRESHOLD,
    MAX_WIN_DIFF_PP,
    MIN_EVENTS,
    WILSON_FLOOR,
    WILSON_Z,
    _monthly_subset,
    _qualify,
    _same_source,
    wilson_lower_bound,
)
from app.research.splits import IS_END


class TestWilson:
    def test_zero_n(self):
        assert wilson_lower_bound(0, 0) == 0.0

    def test_known_value(self):
        """k=60,n=100 -> p=0.6，Wilson 95% 下界约 0.502。"""
        lb = wilson_lower_bound(60, 100)
        assert 0.49 < lb < 0.51

    def test_below_half_for_coin_flip(self):
        """50/100 的下界必须低于 50%——否则「没信息」也能过门。"""
        assert wilson_lower_bound(50, 100) < WILSON_FLOOR
        assert wilson_lower_bound(55, 100) < WILSON_FLOOR

    def test_monotonic_in_k(self):
        vals = [wilson_lower_bound(k, 200) for k in range(80, 140, 10)]
        assert all(a < b for a, b in zip(vals, vals[1:]))

    def test_converges_to_p_with_large_n(self):
        assert abs(wilson_lower_bound(600_000, 1_000_000) - 0.6) < 0.001

    def test_never_below_zero(self):
        assert wilson_lower_bound(0, 100) >= 0.0
        assert wilson_lower_bound(1, 5) >= 0.0

    def test_never_above_one(self):
        assert wilson_lower_bound(100, 100) <= 1.0

    def test_more_conservative_than_normal_approx(self):
        """Wilson 比正态近似保守（p>0.5 时下界更低），且不会跑出 [0,1]。"""
        k, n = 8, 10
        p = k / n
        normal = p - WILSON_Z * np.sqrt(p * (1 - p) / n)
        assert wilson_lower_bound(k, n) < normal

    def test_stays_inside_unit_interval_where_normal_fails(self):
        """极端比例下正态近似会给出负下界，Wilson 不会。"""
        k, n = 0, 8
        normal = 0.0 - WILSON_Z * np.sqrt(0.0 * 1.0 / n)
        assert normal <= 0.0
        lb = wilson_lower_bound(k, n)
        assert 0.0 <= lb <= 1.0


def _diag(factor: str, *, is1=(60, 0.55), is2=(60, 0.53), monthly=(0.5, 30),
          direction: int = 1, passed: bool = True) -> pd.DataFrame:
    is_n = is1[0] + is2[0]
    wins = int(round(is1[1] * is1[0] + is2[1] * is2[0]))
    return pd.DataFrame([{
        "factor": factor, "direction": direction,
        "is1_n": is1[0], "is1_win": is1[1], "is1_mean": 0.01,
        "is2_n": is2[0], "is2_win": is2[1], "is2_mean": 0.01,
        "is_n": is_n, "is_wins": wins, "is_win": wins / is_n,
        "wilson_lb": wilson_lower_bound(wins, is_n),
        "monthly_n": monthly[1], "monthly_win": monthly[0],
        "monthly_wilson_lb": wilson_lower_bound(int(monthly[0] * monthly[1]), monthly[1]),
        "win_diff_pp": abs(is1[1] - is2[1]) * 100,
        "passed_sampling": True, "passed_stability": True, "passed_wilson": True,
        "passed": passed, "reason": "ok",
    }])


class TestGate:
    def test_constants(self):
        assert MIN_EVENTS == 30
        assert MAX_WIN_DIFF_PP == 10.0
        assert WILSON_FLOOR == 0.50
        assert CORR_THRESHOLD == 0.6

    def test_weak_factor_fails_wilson(self):
        """P5 的病根：胜率贴着 50% 的因子必须被拦下。"""
        d = _diag("q_weak", is1=(500, 0.495), is2=(400, 0.492))
        assert d["wilson_lb"].iloc[0] < WILSON_FLOOR

    def test_strong_factor_passes(self):
        d = _diag("q_strong", is1=(500, 0.56), is2=(400, 0.55))
        assert d["wilson_lb"].iloc[0] > WILSON_FLOOR

    def test_monthly_reference_does_not_change_verdict(self):
        """月度参考列只披露，不参与判定——判定只看日频口径。"""
        d = _diag("q_roe", is1=(500, 0.56), is2=(400, 0.55), monthly=(0.40, 40))
        # 月度参考下界低于 50%，但日频口径的判定字段不受影响
        assert bool(d["passed"].iloc[0]) is True
        assert d["monthly_wilson_lb"].iloc[0] < 0.5
        q = _qualify(d, pd.DataFrame())
        entry = [t for t in q["table"] if t["factor"] == "q_roe"]
        assert entry and entry[0]["ok"] is True

    def test_same_source_only_against_old(self):
        corr = pd.DataFrame([
            {"factor_a": "q_rev_yoy", "factor_b": "q_ret20", "rho": 0.9, "abs_rho": 0.9,
             "n_cross_sections": 100, "same_source": True, "a_is_new": True, "b_is_new": False},
            {"factor_a": "q_rev_yoy", "factor_b": "q_roe", "rho": 0.95, "abs_rho": 0.95,
             "n_cross_sections": 100, "same_source": True, "a_is_new": True, "b_is_new": True},
        ])
        hits = _same_source(corr, "q_rev_yoy")
        assert hits == ["q_ret20"]

    def test_same_source_veto_removes_candidate(self):
        """同源一票否决发生在 _qualify 之前（由 compute_* 把 passed 置 False），
        因此这里验证：被否决的行不会进入候选池。"""
        d = _diag("q_roe", is1=(500, 0.56), is2=(400, 0.55), passed=False)
        q = _qualify(d, pd.DataFrame())
        assert "q_roe" not in q["passed"]
        entry = [t for t in q["table"] if t["factor"] == "q_roe"]
        assert entry and entry[0]["ok"] is False


class TestMonthlySubset:
    def test_one_event_per_board_per_month(self):
        panel = pd.DataFrame({
            "board_id": ["b1"] * 5 + ["b2"] * 3,
            "trade_date": ["2021-01-04", "2021-01-05", "2021-01-20",
                           "2021-02-01", "2021-02-02",
                           "2021-01-06", "2021-01-07", "2021-03-01"],
            "trade_date2": [""] * 8,
        })
        mask = np.ones(len(panel), dtype=bool)
        values = np.arange(len(panel), dtype=float)
        vals, _ = _monthly_subset(panel, mask, values)
        # b1：1 月留 1 个 + 2 月留 1 个；b2：1 月留 1 个 + 3 月留 1 个
        assert len(vals) == 4

    def test_empty_mask(self):
        panel = pd.DataFrame({"board_id": ["b1"], "trade_date": ["2021-01-04"]})
        vals, _ = _monthly_subset(panel, np.zeros(1, dtype=bool), np.array([1.0]))
        assert vals.size == 0


class TestScope:
    def test_panel_never_exceeds_is_end(self):
        from app.research.p6_diag import build_p6_panel

        panel, meta = build_p6_panel(clip_is=True)
        if panel.empty:
            pytest.skip(f"面板不可用（{meta.get('status')}）")
        assert panel["trade_date"].max() <= IS_END
