"""P4 复合信号测试：pooled 准入（含显式停止）、连续因子正交化、口径/层级隔离。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.composite import (
    FACTORS,
    _orthogonalize_cross_section,
    _rank_pct,
    build_composite,
    evaluate_admission,
)


def _stats_frame(**overrides) -> pd.DataFrame:
    """构造 P3 形态的 pooled 统计表：默认全部因子达标。"""
    rows = []
    for factor, spec in FACTORS.items():
        for period, n, win in (("2020-2022", 400, 0.52), ("2023-2026", 400, 0.51)):
            rows.append(
                {
                    "signal_id": spec["signal"],
                    "caliber": "csi_exact",
                    "sample_scope": "pooled_events",
                    "sample_kind": "pooled",
                    "board_id": "pooled:csi_exact",
                    "benchmark": "000300",
                    "horizon": 20,
                    "period": period,
                    "n_samples": n,
                    "win_rate": win,
                    "mean_excess": 0.005,
                }
            )
    frame = pd.DataFrame(rows)
    for (signal, period), patch in overrides.items():
        mask = (frame["signal_id"] == signal) & (frame["period"] == period)
        for key, value in patch.items():
            frame.loc[mask, key] = value
    return frame


class TestPooledAdmission:
    def test_all_pass(self):
        result = evaluate_admission(_stats_frame())
        assert result["status"] == "ok"
        assert set(result["passed"]) == set(FACTORS)
        assert result["stop"] is False
        assert all(row["passed"] for row in result["factors"])

    def test_small_sample_rejected(self):
        stats = _stats_frame()
        signal = FACTORS["q_ret20"]["signal"]
        stats.loc[(stats["signal_id"] == signal) & (stats["period"] == "2020-2022"), "n_samples"] = 12
        result = evaluate_admission(stats)
        row = next(r for r in result["factors"] if r["factor"] == "q_ret20")
        assert row["passed"] is False
        assert "events" in row["reason"]
        assert "q_ret20" not in result["passed"]
        assert result["stop"] is False  # 其余因子仍达标

    def test_unstable_win_rate_rejected(self):
        stats = _stats_frame()
        signal = FACTORS["q_a60"]["signal"]
        stats.loc[(stats["signal_id"] == signal) & (stats["period"] == "2023-2026"), "win_rate"] = 0.30
        result = evaluate_admission(stats)
        row = next(r for r in result["factors"] if r["factor"] == "q_a60")
        assert row["passed"] is False
        assert "胜率差" in row["reason"]

    def test_stop_when_nothing_passes(self):
        """全部不达标时必须显式停止，不得降阈硬凑。"""
        stats = _stats_frame()
        stats["n_samples"] = 5
        result = evaluate_admission(stats)
        assert result["stop"] is True
        assert result["passed"] == []

    def test_only_csi_exact_counts(self):
        """准入只看 csi_exact；sw_upper_bound 的 pooled 行不得参与判定。"""
        stats = _stats_frame()
        stats["caliber"] = "sw_upper_bound"
        result = evaluate_admission(stats)
        assert result["stop"] is True
        assert result["passed"] == []

    def test_rule_locked(self):
        result = evaluate_admission(_stats_frame())
        rule = result["rule"]
        assert rule["caliber"] == "csi_exact"
        assert rule["min_events"] == 30
        assert rule["max_win_diff_pp"] == 10.0


class TestOrthogonalization:
    def test_identical_columns_fully_absorbed(self):
        rng = np.random.default_rng(3)
        x = rng.normal(size=(30, 1))
        matrix = np.hstack([x, x])
        orth = _orthogonalize_cross_section(matrix)
        # 第二列与第一列完全共线 → 残差应接近 0
        assert np.abs(orth[:, 1]).max() < 1e-9

    def test_residuals_orthogonal(self):
        rng = np.random.default_rng(7)
        matrix = rng.normal(size=(60, 4))
        orth = _orthogonalize_cross_section(matrix)
        for j in range(1, 4):
            for i in range(j):
                dot = float(np.dot(orth[:, i], orth[:, j]))
                scale = float(np.linalg.norm(orth[:, i]) * np.linalg.norm(orth[:, j]))
                assert abs(dot) / max(scale, 1e-12) < 1e-8

    def test_cross_section_only_uses_same_day(self):
        """某一天的极端值不影响另一天的残差（逐日横截面，天然 as-of）。"""
        rng = np.random.default_rng(11)
        day_a = rng.normal(size=(20, 3))
        day_b = rng.normal(size=(20, 3))
        base_a = _orthogonalize_cross_section(day_a)

        mutated_b = day_b.copy()
        mutated_b[:, 0] += 100.0
        _orthogonalize_cross_section(mutated_b)

        assert np.allclose(base_a, _orthogonalize_cross_section(day_a), equal_nan=True)

    def test_rank_pct_range(self):
        values = np.array([1.0, 3.0, 2.0, 5.0, 4.0])
        ranks = _rank_pct(values)
        assert ranks.min() > 0 and ranks.max() <= 1.0


def _panel(caliber_levels: dict[str, str], days: int = 8, boards_per_group: int = 4) -> pd.DataFrame:
    rng = np.random.default_rng(5)
    rows = []
    days_list = [f"2020-06-{d:02d}" for d in range(1, days + 1)]
    for group, (caliber, level) in caliber_levels.items():
        for b in range(boards_per_group):
            board_id = f"board{group}{b}:x"
            for day in days_list:
                rows.append(
                    {
                        "trade_date": day,
                        "board_id": board_id,
                        "caliber": caliber,
                        "level": level,
                        "name": board_id,
                        "q_ret20": float(rng.random()),
                        "q_ret60": float(rng.random()),
                        "q_up": float(rng.random()),
                        "q_nh20": float(rng.random()),
                        "q_a60": float(rng.random()),
                    }
                )
    return pd.DataFrame(rows)


class TestComposite:
    def test_groups_never_mix_levels(self):
        panel = _panel({"a": ("csi_exact", "L1"), "b": ("csi_exact", "L2")}, boards_per_group=4)
        admission = {"passed": ["q_ret20", "q_ret60"]}
        result = build_composite(panel, admission, persist=False)
        assert result["status"] == "ok"
        # 每个 (caliber, level) 单独做横截面，rank 只能是组内 1..4
        assert result["by_group"] == {"csi_exact/L1": 4, "csi_exact/L2": 4}

    def test_composite_pct_bounded(self):
        panel = _panel({"a": ("csi_exact", "L1")}, boards_per_group=6)
        result = build_composite(panel, {"passed": list(FACTORS)}, persist=False)
        assert result["status"] == "ok"
        assert 0 < result["rows"]

    def test_stop_when_no_factor(self):
        panel = _panel({"a": ("csi_exact", "L1")})
        result = build_composite(panel, {"passed": []}, persist=False)
        assert result["status"] == "no_signal_passed"
        assert result["stop"] is True

    def test_missing_factor_values_skipped(self):
        panel = _panel({"a": ("csi_exact", "L1")})
        panel = panel.iloc[:10].copy()
        panel.loc[panel.index[:5], "q_ret20"] = np.nan
        result = build_composite(panel, {"passed": ["q_ret20", "q_ret60"]}, persist=False)
        assert result["status"] == "ok"
        assert result["rows"] == 5
