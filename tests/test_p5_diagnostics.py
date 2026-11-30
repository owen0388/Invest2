"""P5 诊断矩阵：方向双向、同源判定、IS 裁剪、训练窗越界必抛。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.diagnostics import (
    ALL_FACTORS,
    CORR_THRESHOLD,
    NEW_FACTORS,
    OLD_FACTORS,
    _correlation_matrix,
    _factor_events,
    _qualified_factors,
)
from app.research.splits import IS_END, OOSLeakError


def _panel(days: int = 40, boards: int = 8, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-04", periods=days)]
    rows = []
    for day in dates:
        for b in range(boards):
            row = {
                "trade_date": day,
                "board_id": f"csi:{b:06d}.SH",
                "caliber": "csi_exact",
                "level": "L1",
                "ret20": rng.normal(),
                "ret60": rng.normal(),
                "excess_000300_20": rng.normal(0, 0.05),
            }
            for f in ALL_FACTORS:
                row[f] = rng.random()
            rows.append(row)
    return pd.DataFrame(rows)


class TestDirection:
    def test_both_directions_are_defined(self):
        """每个因子都要能算 +1 与 -1 两个方向的事件。"""
        panel = _panel()
        for f in ("q_ret20", "q_pb"):
            up = _factor_events(panel, f, +1)
            down = _factor_events(panel, f, -1)
            assert up.sum() > 0
            assert down.sum() > 0
            assert not (up & down).any(), "同一行不可能同时是高檔与低档触发"

    def test_high_low_thresholds_differ(self):
        panel = _panel()
        hi = panel["q_pb"] >= 0.8
        lo = panel["q_pb"] <= 0.2
        assert (hi.sum() + lo.sum()) <= len(panel)

    def test_factor_sets(self):
        assert set(OLD_FACTORS) == {"q_ret20", "q_ret60", "q_up", "q_nh20", "q_a60"}
        assert set(NEW_FACTORS) == {
            "q_pb", "q_ep", "q_dv", "q_turn", "q_amt_share", "q_turn_disp",
            "q_mf", "q_margin", "q_hk",
        }
        assert set(ALL_FACTORS) == set(OLD_FACTORS) | set(NEW_FACTORS)


class TestCorrelation:
    def test_identical_factor_is_flagged_same_source(self):
        panel = _panel()
        panel["q_pb"] = panel["q_ret20"]  # 制造完全同源
        corr = _correlation_matrix(panel)
        pair = corr[
            ((corr["factor_a"] == "q_pb") & (corr["factor_b"] == "q_ret20"))
            | ((corr["factor_a"] == "q_ret20") & (corr["factor_b"] == "q_pb"))
        ]
        assert not pair.empty
        assert bool(pair["same_source"].iloc[0])
        assert abs(pair["rho"].iloc[0]) > CORR_THRESHOLD

    def test_independent_factor_not_flagged(self):
        panel = _panel(seed=11)
        corr = _correlation_matrix(panel)
        # 随机独立生成的两列不应被判同源（阈值 0.6）
        assert (corr["same_source"].sum()) <= 2

    def test_threshold_constant(self):
        assert CORR_THRESHOLD == 0.6


class TestQualified:
    def _diag(self, factor: str, passed_dirs: list[int], win: dict[int, list[float]]) -> pd.DataFrame:
        rows = []
        for d in (+1, -1):
            for period, w in zip(("IS1", "IS2"), win[d]):
                rows.append({
                    "factor": factor, "direction": d, "period": period, "state": "all",
                    "n_samples": 100, "win_rate": w, "passed": d in passed_dirs,
                    "mean_excess": 0.01,
                })
        return pd.DataFrame(rows)

    def test_no_pass_direction_is_rejected(self):
        df = self._diag("q_pb", [], {1: [0.5, 0.5], -1: [0.5, 0.5]})
        out = _qualified_factors(df, pd.DataFrame())
        entry = [a for a in out["table"] if a["factor"] == "q_pb"][0]
        assert entry["ok"] is False
        assert "两个方向都未过" in entry["reason"]

    def test_better_direction_wins(self):
        df = self._diag("q_pb", [1, -1], {1: [0.6, 0.62], -1: [0.45, 0.44]})
        out = _qualified_factors(df, pd.DataFrame())
        entry = [a for a in out["table"] if a["factor"] == "q_pb"][0]
        assert entry["direction"] == 1

    def test_same_source_blocks_entry(self):
        df = self._diag("q_pb", [1], {1: [0.6, 0.61], -1: [0.4, 0.41]})
        corr = pd.DataFrame([{
            "factor_a": "q_pb", "factor_b": "q_ret20", "rho": 0.9, "abs_rho": 0.9,
            "n_cross_sections": 100, "same_source": True, "a_is_new": True, "b_is_new": False,
        }])
        out = _qualified_factors(df, corr)
        entry = [a for a in out["table"] if a["factor"] == "q_pb"][0]
        assert entry["ok"] is False
        assert "同源" in entry["reason"]
        assert "q_pb" not in out["passed"]

    def test_same_source_only_counts_old_factors(self):
        """新因子彼此高度相关不算「同源重复」——同源的对象只能是既有旧因子。"""
        df = self._diag("q_pb", [1], {1: [0.6, 0.61], -1: [0.4, 0.41]})
        corr = pd.DataFrame([{
            "factor_a": "q_pb", "factor_b": "q_turn", "rho": 0.95, "abs_rho": 0.95,
            "n_cross_sections": 100, "same_source": True, "a_is_new": True, "b_is_new": True,
        }])
        out = _qualified_factors(df, corr)
        entry = [a for a in out["table"] if a["factor"] == "q_pb"][0]
        assert entry["ok"] is True


class TestISScope:
    def test_screening_panel_never_reaches_oos(self):
        from app.research.diagnostics import build_diagnostic_panel

        panel, meta = build_diagnostic_panel(clip_is=True)
        if panel.empty:
            pytest.skip(f"诊断面板不可用（{meta.get('status')}）")
        assert panel["trade_date"].max() <= IS_END
        assert meta["is_clipped"] is True

    def test_window_selection_raises_on_lookahead(self):
        """walk-forward 训练窗的守卫是「不得前视」，不是「不得越过 IS_END」。"""
        from app.research.validation import _window_factor_selection

        panel = _panel(days=60)
        panel["trade_date"] = (
            pd.date_range("2024-10-01", periods=60, freq="B").strftime("%Y-%m-%d")
            .repeat(panel["board_id"].nunique())
        )
        with pytest.raises(OOSLeakError):
            _window_factor_selection(
                panel, "2024-10-01", "2024-12-31",
                candidates=["q_ret20"], hold_start="2024-12-01",
            )

    def test_window_selection_allows_post_is_training(self):
        """后段窗口训练数据跨过 IS_END 是设计允许的（逐窗自适应），只要不前视。"""
        from app.research.validation import _window_factor_selection

        panel = _panel(days=300)
        n = panel["board_id"].nunique()
        panel["trade_date"] = (
            pd.date_range("2024-01-02", periods=300, freq="B").strftime("%Y-%m-%d").repeat(n)
        )
        sel = _window_factor_selection(
            panel, "2024-01-02", "2025-01-31",
            candidates=["q_ret20"], hold_start="2025-02-03",
        )
        assert isinstance(sel, dict)
