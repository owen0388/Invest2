"""P3 信号层测试：分位窗口 / 事件去重 / 尾部截断 / as-of / findings 结构。

核心是四条「不许错」的纪律，每条都用合成数据钉死：

* ``min_periods`` 必须让前 60 个交易日之后的窗口立刻可用（否则 2020 年整年空值）；
* as-of 分位不得受未来数据影响（改未来值，过去的档位一个都不能变）；
* 事件去重必须按 False→True 上升沿计数，不能把连续触发日当独立事件；
* 尾部窗口不满时未来收益必须是 NaN，禁止用局部收益顶替。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db.lake import read_dataset, upsert_dimension, upsert_year_partition

BOARDS = (
    ("csi:000932.SH", "csi", "消费", "L1"),
    ("sw:801780.SI", "sw", "银行", "L1"),
)


def _seed_layer3(settings, n_days: int = 320) -> list[str]:
    """造一份最小的 Layer 3（2 板块 × n_days）+ 两个基准，供信号层使用。"""
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=n_days)]

    trend_rows, breadth_rows = [], []
    for k, (board_id, caliber, name, level) in enumerate(BOARDS):
        # 确定性波动（不用随机数，保证测试可复现）
        steps = np.sin(np.arange(n_days) / 7.0 + k) * 0.01 + np.cos(np.arange(n_days) / 23.0) * 0.004
        close = 100.0 * np.exp(np.cumsum(steps))
        ret20 = pd.Series(close).pct_change(20).to_numpy()
        ret60 = pd.Series(close).pct_change(60).to_numpy()
        up = 0.5 + 0.25 * np.sin(np.arange(n_days) / 11.0 + k)
        for i, day in enumerate(dates):
            trend_rows.append(
                {
                    "trade_date": day, "board_id": board_id, "caliber": caliber, "name": name,
                    "close": float(close[i]), "ma_align": "bull" if i % 7 < 4 else "bear",
                    "ret20": ret20[i], "ret60": ret60[i], "year": int(day[:4]),
                    "source": "test", "fetched_at": "2026-01-01T00:00:00Z",
                }
            )
            breadth_rows.append(
                {
                    "trade_date": day, "board_id": board_id, "caliber": "csi_exact" if caliber == "csi" else "sw_upper_bound",
                    "up_ratio": float(up[i]), "new_high_20_ratio": float(up[i] * 0.4),
                    "above_ma60_ratio": float(up[i] * 0.8), "above_ma20_ratio": float(up[i] * 0.9),
                    "raw_member_count": 30, "valid_member_count": 28, "year": int(day[:4]),
                    "source": "test", "fetched_at": "2026-01-01T00:00:00Z",
                }
            )

    trend = pd.DataFrame(trend_rows)
    breadth = pd.DataFrame(breadth_rows)
    for year, chunk in trend.groupby("year"):
        upsert_year_partition(chunk, "research", "board_trend", pk=("trade_date", "board_id"), source="test")
    for year, chunk in breadth.groupby("year"):
        upsert_year_partition(
            chunk, "research", "board_breadth", pk=("trade_date", "board_id", "caliber"), source="test"
        )

    bench_rows = []
    for code, base in (("000300.SH", 4000.0), ("000985.CSI", 4500.0)):
        for i, day in enumerate(dates):
            bench_rows.append(
                {
                    "trade_date": day, "ts_code": code,
                    "close": base * (1.0 + 0.04 * np.sin(i / 37.0)),
                    "instrument_id": f"index:{code}", "source": "test", "year": int(day[:4]),
                    "fetched_at": "2026-01-01T00:00:00Z",
                }
            )
    index = pd.DataFrame(bench_rows)
    for year, chunk in index.groupby("year"):
        upsert_year_partition(chunk, "normalized", "index_daily", pk=("trade_date", "ts_code"), source="test")
    return dates


class TestQuantileWindow:
    def test_min_periods_expanding_then_rolling(self):
        from app.research.signals import QUANTILE_MIN_PERIODS, _rolling_pct_rank

        rng = np.random.default_rng(7)
        series = pd.Series(rng.normal(size=400).cumsum())

        ranks = _rolling_pct_rank(series)
        # 前 59 个观测不足以算分位
        assert ranks.iloc[: QUANTILE_MIN_PERIODS - 1].isna().all()
        assert not np.isnan(ranks.iloc[QUANTILE_MIN_PERIODS - 1])

        # 第 60 个观测：用当时的全部 60 个观测（扩张窗口），不是 250
        expected_60 = series.iloc[:60].rank(pct=True).iloc[-1]
        assert ranks.iloc[59] == pytest.approx(expected_60, abs=1e-12)

        # 第 150 个观测：窗口内只有 151 个观测（扩张期）
        expected_150 = series.iloc[:151].rank(pct=True).iloc[-1]
        assert ranks.iloc[150] == pytest.approx(expected_150, abs=1e-12)

        # 第 300 个观测：已切换为固定 250 日滚动窗口
        expected_300 = series.iloc[51:301].rank(pct=True).iloc[-1]
        assert ranks.iloc[300] == pytest.approx(expected_300, abs=1e-12)

    def test_no_future_leakage(self):
        """改未来值不能影响过去任何一天的分位。"""
        from app.research.signals import _rolling_pct_rank

        rng = np.random.default_rng(11)
        base = pd.Series(rng.normal(size=400).cumsum())
        r1 = _rolling_pct_rank(base)

        mutated = base.copy()
        mutated.iloc[300:] = mutated.iloc[300:] * 10.0 + 1e6
        r2 = _rolling_pct_rank(mutated)

        # 索引 299 的窗口是 [50, 299]，完全不含被改动的 300 及以后
        pd.testing.assert_series_equal(r1.iloc[:300], r2.iloc[:300])

    def test_quantile_is_available_in_early_2020(self, p1_env):
        """回归：min_periods 若写成 250，2020 年整年会全空。"""
        from app.research.signals import build_signal_panel

        _seed_layer3(p1_env, n_days=300)
        panel, meta = build_signal_panel()
        assert meta["first_quantile_date"] != "unknown"
        # 第 60 个交易日之后必须有分位
        first_valid = panel.loc[panel["q_a60"].notna(), "trade_date"].min()
        assert first_valid == panel["trade_date"].sort_values().unique()[59]


class TestEventDedup:
    def test_rising_edge_only(self):
        from app.research.signal_stats import _event_mask

        signal = pd.Series([False, True, True, False, True, True, True, False, False, True])
        events = _event_mask(signal)
        assert int(events.sum()) == 3  # 三个独立触发段
        assert list(events[events].index) == [1, 4, 9]

    def test_event_count_smaller_than_active_days(self, p1_env):
        from app.research.signal_stats import compute_signal_stats
        from app.research.signals import build_signal_panel

        _seed_layer3(p1_env, n_days=200)
        panel, _ = build_signal_panel()
        compute_signal_stats(panel, persist=False, periods=("full",))

        stats = read_dataset("signal_stats", "findings")
        # persist=False 时不应落盘
        assert stats.empty

        result = compute_signal_stats(panel, persist=True, periods=("full",))
        assert result["status"] == "ok"
        stats = read_dataset("signal_stats", "findings")
        ev = stats[stats["sample_scope"] == "events"]
        act = stats[stats["sample_scope"] == "active_days"]
        # 用对齐后的键比较：events 样本数必须 <= active_days
        key = ["signal_id", "caliber", "board_id", "benchmark", "horizon", "period"]
        left = ev.set_index(key)["n_samples"]
        right = act.set_index(key)["n_samples"]
        joined = pd.concat({"events": left, "active": right}, axis=1).dropna()
        assert not joined.empty
        assert (joined["events"] <= joined["active"]).all()


class TestTailTruncation:
    def test_forward_windows_are_nan_at_tail(self, p1_env):
        from app.research.signals import HORIZONS, build_signal_panel

        _seed_layer3(p1_env, n_days=200)
        panel, _ = build_signal_panel()

        for horizon in HORIZONS:
            last = panel.groupby("board_id", observed=True)[f"fwd_ret_{horizon}"].tail(horizon)
            assert last.isna().all(), f"{horizon} 日窗口末端应为 NaN"
            # 倒数第 horizon+1 个必须有效（说明不是整列 NaN）
            probe = (
                panel.sort_values(["board_id", "trade_date"])
                .groupby("board_id", observed=True)[f"fwd_ret_{horizon}"]
                .nth(-(horizon + 1))
            )
            assert probe.notna().all()

    def test_no_local_return_substitution(self, p1_env):
        """60 日窗口不足时不得用「实际只有几天」的收益顶替。"""
        from app.research.signals import build_signal_panel

        _seed_layer3(p1_env, n_days=200)
        panel, _ = build_signal_panel()
        sub = panel[panel["board_id"] == BOARDS[0][0]].sort_values("trade_date").reset_index(drop=True)

        # 倒数第 30 个位置：60 日窗口没满 → NaN，20 日窗口已满 → 有值
        idx = len(sub) - 30
        assert np.isnan(sub.loc[idx, "fwd_ret_60"])
        assert not np.isnan(sub.loc[idx, "fwd_ret_20"])
        assert sub.loc[idx, "fwd_ret_20"] == pytest.approx(
            sub.loc[len(sub) - 10, "close"] / sub.loc[idx, "close"] - 1.0, abs=1e-12
        )

    def test_excess_uses_same_horizon_for_benchmark(self, p1_env):
        from app.research.signals import build_signal_panel

        _seed_layer3(p1_env, n_days=200)
        panel, _ = build_signal_panel()
        sub = panel[panel["board_id"] == BOARDS[0][0]].sort_values("trade_date").reset_index(drop=True)
        i = 100
        bench = read_dataset("index_daily", "normalized", date_col="trade_date")
        bench = bench[bench["ts_code"] == "000300.SH"].sort_values("trade_date").reset_index(drop=True)
        bench_ret = bench.loc[i + 20, "close"] / bench.loc[i, "close"] - 1.0
        expected = sub.loc[i + 20, "close"] / sub.loc[i, "close"] - 1.0 - bench_ret
        assert sub.loc[i, "excess_000300_20"] == pytest.approx(expected, abs=1e-10)


class TestAsOfDiscipline:
    def test_recompute_matches_with_past_only(self, p1_env):
        from app.research.signals import build_signal_panel

        _seed_layer3(p1_env, n_days=320)
        panel, _ = build_signal_panel()
        board = panel[panel["board_id"] == BOARDS[0][0]].sort_values("trade_date").reset_index(drop=True)

        probe = 260
        history = board.loc[:probe, "ret20"]  # 只用当天及之前
        expected = history.iloc[-250:].rank(pct=True).iloc[-1]
        assert board.loc[probe, "q_ret20"] == pytest.approx(expected, abs=1e-12)

        # 与「用未来数据重算」的结果不能相同（否则说明窗口混入了未来）
        full = board["ret20"].rank(pct=True).iloc[probe]
        assert board.loc[probe, "q_ret20"] != pytest.approx(full, abs=1e-12)


class TestFindingsSchema:
    FORBIDDEN = ("score", "rank", "recommend", "rating", "target_price", "buy", "sell", "weight_")

    @pytest.fixture()
    def findings(self, p1_env):
        from app.research.findings import refresh_findings

        _seed_layer3(p1_env, n_days=200)
        refresh_findings(persist=True)
        return {name: read_dataset(name, "findings")
                for name in ("signal_stats", "signal_stability", "signal_correlation")}

    def test_no_scoring_or_recommendation_columns(self, findings):
        for name, df in findings.items():
            assert not df.empty, f"{name} 不应为空"
            for col in df.columns:
                lowered = col.lower()
                for bad in self.FORBIDDEN:
                    assert bad not in lowered, f"{name}.{col} 含禁用语义 {bad}"

    def test_caliber_isolation(self, findings):
        stats = findings["signal_stats"]
        assert set(stats["caliber"].unique()) <= {"csi_exact", "sw_upper_bound"}
        # 单板块行必须与 caliber 前缀一致，池化行必须显式标注
        board_rows = stats[stats["sample_kind"] == "board"]
        assert (board_rows.loc[board_rows["caliber"] == "csi_exact", "board_id"].str.startswith("csi:")).all()
        assert (board_rows.loc[board_rows["caliber"] == "sw_upper_bound", "board_id"].str.startswith("sw:")).all()
        pooled = stats[stats["sample_kind"] == "pooled"]
        assert pooled["board_id"].str.startswith("pooled:").all()

    def test_insufficient_sample_flag_uses_events(self, findings):
        stats = findings["signal_stats"]
        ev = stats[stats["sample_scope"] == "events"]
        assert (ev["insufficient_sample"] == (ev["n_samples"] < 30)).all()
        # 采样日与基准日不做样本量标注；pooled_events 同属 events 口径，也要标注
        non_ev = stats[stats["sample_scope"].isin(["active_days", "baseline_days", "pooled_active_days"])]
        assert not non_ev["insufficient_sample"].any()
        pooled_ev = stats[stats["sample_scope"] == "pooled_events"]
        assert (pooled_ev["insufficient_sample"] == (pooled_ev["n_samples"] < 30)).all()

    def test_stability_flags_threshold(self, findings):
        stab = findings["signal_stability"]
        assert set(stab["unstable"].unique()) <= {True, False}
        flagged = stab["win_rate_diff_pp"].abs() > 10.0
        assert (stab["unstable"] == flagged).all()
