"""P5 样本外验证：随机零分布确定性、百分位顺序、walk-forward 只用窗内数据。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.backtest import TRACKS, BtContext
from app.research.validation import _percentile, random_distribution, walk_forward


def _ctx(days: int = 400, boards: int = 8) -> BtContext:
    ctx = BtContext()
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=days)]
    ctx.dates = dates
    cols = [f"csi:{i:06d}.SH" for i in range(boards)]
    rng = np.random.default_rng(5)
    px = pd.DataFrame(
        {c: 100.0 * np.cumprod(1.0 + rng.normal(0.0004, 0.012, days)) for c in cols},
        index=dates,
    )
    ctx.board_close = px
    ctx.board_ret = px.pct_change()
    ctx.tracks = {"A": cols}
    ctx.tracks.update({k: [] for k in TRACKS if k != "A"})
    ctx.rebalance = {"W": [d for i, d in enumerate(dates) if i % 5 == 0],
                     "M": [d for i, d in enumerate(dates) if i % 20 == 0]}
    ctx.bench = {tag: pd.Series({d: 100 + i * 0.1 for i, d in enumerate(dates)}) for tag in ("000300", "000985")}
    ctx.comp_boards = set(cols)
    return ctx


class TestPercentile:
    def test_monotonic(self):
        v = np.arange(1, 101, dtype=float)
        p95, p99, p992 = _percentile(v, 95), _percentile(v, 99), _percentile(v, 99.2)
        assert p95 < p99 <= p992

    def test_empty_returns_none(self):
        assert _percentile(np.array([]), 99) is None


class TestRandomDistribution:
    @pytest.fixture(scope="class")
    def ctx(self):
        return _ctx()

    def test_deterministic_across_runs(self, ctx):
        a = random_distribution(ctx, "A", "W", "full", seeds=12)
        b = random_distribution(ctx, "A", "W", "full", seeds=12)
        assert a["excess_p99_2"] == b["excess_p99_2"]
        assert a["ann_mean"] == b["ann_mean"]
        assert a["seeds"] == b["seeds"] == 12

    def test_seed_range_recorded(self, ctx):
        d = random_distribution(ctx, "A", "W", "full", seeds=10)
        assert d["seed_from"] == 0 and d["seed_to"] == 9

    def test_percentile_ordering(self, ctx):
        d = random_distribution(ctx, "A", "W", "full", seeds=40)
        assert d["ann_p05"] <= d["ann_p95"] <= d["ann_p99"] <= d["ann_p99_2"]

    def test_uses_same_track(self, ctx):
        d = random_distribution(ctx, "A", "W", "full", seeds=5)
        assert d["track"] == "A" and d["freq"] == "W" and d["segment"] == "full"


class TestWalkForward:
    @pytest.fixture(scope="class")
    def panel(self):
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=1200)]
        rows = []
        rng = np.random.default_rng(9)
        for day in dates:
            for b in range(8):
                rows.append({
                    "trade_date": day,
                    "board_id": f"csi:{b:06d}.SH",
                    "caliber": "csi_exact",
                    "level": "L1",
                    "ret60": rng.normal(),
                    "q_ret20": rng.random(),
                    "q_pb": rng.random(),
                    "excess_000300_20": rng.normal(0, 0.04),
                })
        return pd.DataFrame(rows)

    def test_windows_have_no_lookahead(self, panel):
        out = walk_forward(_ctx(days=1200), panel, track="A", candidates=["q_ret20"], seeds=5)
        if out.get("status") != "ok":
            pytest.skip(f"walk-forward 不可用（{out.get('status')}）")
        for w in out["windows"]:
            assert w["train_end"] < w["hold_start"]

    def test_training_only_sees_window_data(self, panel):
        """把持有窗之后的数据全部打乱，训练出的因子组合不得改变。"""
        from app.research.validation import _window_factor_selection

        train_start, train_end = "2020-01-02", "2021-12-31"
        base = _window_factor_selection(panel, train_start, train_end, candidates=["q_ret20", "q_pb"])

        scrambled = panel.copy()
        after = scrambled["trade_date"] > train_end
        scrambled.loc[after, "q_ret20"] = 1.0 - scrambled.loc[after, "q_ret20"]
        scrambled.loc[after, "q_pb"] = 1.0 - scrambled.loc[after, "q_pb"]
        after_sel = _window_factor_selection(scrambled, train_start, train_end,
                                            candidates=["q_ret20", "q_pb"])
        assert base == after_sel

    def test_selection_reports_directions(self, panel):
        from app.research.validation import _window_factor_selection

        sel = _window_factor_selection(panel, "2020-01-02", "2021-12-31", candidates=["q_ret20"])
        for v in sel.values():
            assert v in (1, -1)

    def test_walk_forward_returns_excess_series(self, panel):
        out = walk_forward(_ctx(days=1200), panel, track="A", candidates=["q_ret20"], seeds=5)
        if out.get("status") != "ok":
            pytest.skip("walk-forward 不可用")
        assert out["n_windows"] == len(out["windows"])
        assert all("excess_vs_bench" in w for w in out["windows"])
        assert out["random_null_p99_2"] is not None
