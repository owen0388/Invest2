"""双口径差异监控与 Layer 3 刷新幂等测试。

监控口径（P3 指令第 2 节第 3 条修订版）：两套口径「各自全板块每日均值 up_ratio」之差，
|diff| > 5pp 且连续 5 个交易日才告警。这里用合成数据钉死「连续」这个条件——
单日尖峰绝不能告警，否则告警会失去意义。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import pytest

from app.db.lake import read_dataset, upsert_year_partition


def _seed_breadth(diffs_pp: list[float], boards: int = 2) -> list[str]:
    """造 csi / sw 两套口径的 board_breadth，使每日均值差 = diffs_pp。"""
    from app.core.config import get_settings

    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-01-04", periods=len(diffs_pp))]
    rows = []
    for i, (day, diff) in enumerate(zip(dates, diffs_pp)):
        csi = 0.50
        sw = 0.50 - diff / 100.0
        for k in range(boards):
            rows.append(
                {
                    "trade_date": day, "board_id": f"csi:00093{k}.SH", "caliber": "csi_exact",
                    "up_ratio": csi, "valid_member_count": 40, "raw_member_count": 40,
                    "new_high_20_ratio": 0.1, "above_ma60_ratio": 0.5, "above_ma20_ratio": 0.5,
                    "year": int(day[:4]), "source": "test", "fetched_at": "2026-01-01T00:00:00Z",
                }
            )
            rows.append(
                {
                    "trade_date": day, "board_id": f"sw:80178{k}.SI", "caliber": "sw_upper_bound",
                    "up_ratio": sw, "valid_member_count": 80, "raw_member_count": 80,
                    "new_high_20_ratio": 0.1, "above_ma60_ratio": 0.5, "above_ma20_ratio": 0.5,
                    "year": int(day[:4]), "source": "test", "fetched_at": "2026-01-01T00:00:00Z",
                }
            )
    frame = pd.DataFrame(rows)
    for year, chunk in frame.groupby("year"):
        upsert_year_partition(
            chunk, "research", "board_breadth", pk=("trade_date", "board_id", "caliber"), source="test"
        )
    return dates


class TestCaliberDiffMonitor:
    def test_persistent_gap_triggers_alert(self, p1_env):
        from app.research.monitor import compute_caliber_diff

        _seed_breadth([6.0] * 7)
        result = compute_caliber_diff(persist=False)
        assert result["status"] == "ok"
        assert result["rows"] == 7
        # 第 1~4 天连续但未满 5 天 → 不告警；第 5 天起告警
        assert result["alert_days"] == 3
        assert len(result["alert_windows"]) == 1
        window = result["alert_windows"][0]
        assert window["start"] == result["first_date"]
        assert window["peak_pp"] == pytest.approx(6.0, abs=1e-6)

    def test_single_day_spike_does_not_alert(self, p1_env):
        from app.research.monitor import compute_caliber_diff

        _seed_breadth([1.0, 1.0, 8.0, 1.0, 1.0, 1.0])
        result = compute_caliber_diff(persist=False)
        assert result["alert_days"] == 0
        assert result["over_threshold_days"] == 1
        assert result["max_abs_diff_pp"] == pytest.approx(8.0, abs=1e-6)
        assert result["alert_windows"] == []

    def test_negative_gap_also_counts(self, p1_env):
        from app.research.monitor import compute_caliber_diff

        _seed_breadth([-6.0] * 6)
        result = compute_caliber_diff(persist=False)
        assert result["alert_days"] == 2
        assert result["max_diff_signed_pp"] < 0

    def test_persist_writes_layer3(self, p1_env):
        from app.research.monitor import compute_caliber_diff

        _seed_breadth([2.0] * 3)
        compute_caliber_diff(persist=True)
        stored = read_dataset("caliber_diff", "research", date_col="trade_date")
        assert len(stored) == 3
        assert set(["trade_date", "diff_pp", "alert", "over_streak", "fetched_at"]).issubset(stored.columns)


class TestLayer3Idempotent:
    def test_window_fingerprint_stable_and_sensitive(self, p1_env):
        from app.research.idempotent import compare_windows, window_fingerprint

        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2022-01-04", periods=20)]
        frame = pd.DataFrame(
            {
                "trade_date": dates, "board_id": ["csi:000932.SH"] * 20, "caliber": ["csi"] * 20,
                "name": ["消费"] * 20, "close": np.linspace(100, 120, 20), "year": [2022] * 20,
                "source": ["test"] * 20, "fetched_at": ["2026-01-01T00:00:00Z"] * 20,
            }
        )
        upsert_year_partition(frame, "research", "board_trend", pk=("trade_date", "board_id"), source="test")

        first = window_fingerprint("board_trend", dates[0], dates[-1])
        second = window_fingerprint("board_trend", dates[0], dates[-1])
        assert first["fingerprint"] == second["fingerprint"]
        assert compare_windows([(first, second)])["identical"] is True

        # 血缘字段不参与指纹
        touched = frame.copy()
        touched["fetched_at"] = "2027-01-01T00:00:00Z"
        upsert_year_partition(touched, "research", "board_trend", pk=("trade_date", "board_id"), source="test")
        assert window_fingerprint("board_trend", dates[0], dates[-1])["fingerprint"] == first["fingerprint"]

        # 数值改动必须被检出
        changed = frame.copy()
        changed.loc[0, "close"] = 999.0
        upsert_year_partition(changed, "research", "board_trend", pk=("trade_date", "board_id"), source="test")
        third = window_fingerprint("board_trend", dates[0], dates[-1])
        assert third["fingerprint"] != first["fingerprint"]
        assert compare_windows([(first, third)])["identical"] is False

    def test_recompute_trend_twice_is_identical(self, p1_env):
        """真跑一次 compute_board_trend，再跑一次，落盘内容必须完全一致。"""
        from app.db.models import BoardMaster
        from app.db.sqlite import session_scope
        from app.research.idempotent import window_fingerprint
        from app.research.trend import compute_board_trend

        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2021-03-01", periods=200)]
        rows = []
        for code, base in (("000932.SH", 5000.0), ("000300.SH", 4000.0), ("000985.CSI", 4500.0)):
            for i, day in enumerate(dates):
                rows.append(
                    {
                        "trade_date": day, "ts_code": code,
                        "close": base * (1.0 + 0.05 * np.sin(i / 29.0)),
                        "amount": 1.0e8 * (1.0 + 0.2 * np.cos(i / 17.0)),
                        "instrument_id": f"index:{code}", "source": "test", "year": int(day[:4]),
                        "fetched_at": "2026-01-01T00:00:00Z",
                    }
                )
        index = pd.DataFrame(rows)
        for year, chunk in index.groupby("year"):
            upsert_year_partition(chunk, "normalized", "index_daily", pk=("trade_date", "ts_code"), source="test")

        with session_scope(p1_env.db_path) as session:
            session.merge(
                BoardMaster(
                    board_id="csi:000932.SH", caliber="csi", name="消费", level="L1",
                    index_code="000932.SH", price_source="official", member_caliber="csi_exact",
                    member_count=50, source="test", updated_at="2026-01-01T00:00:00Z",
                )
            )

        first = compute_board_trend(start=dates[0], end=dates[-1])
        assert first["status"] == "ok"
        fp1 = window_fingerprint("board_trend", dates[0], dates[-1])

        second = compute_board_trend(start=dates[0], end=dates[-1])
        fp2 = window_fingerprint("board_trend", dates[0], dates[-1])

        assert first["rows"] == second["rows"]
        assert fp1["fingerprint"] == fp2["fingerprint"]

    def test_prune_removes_rows_beyond_end(self, p1_env):
        """上限收敛后，旧分区里越界的行必须被清掉（P2 的 11-25 脏行就是这么来的）。"""
        from app.db.lake import prune_after
        from app.research.trend import compute_board_trend

        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2023-01-03", periods=30)]
        frame = pd.DataFrame(
            {
                "trade_date": dates, "board_id": ["csi:000932.SH"] * 30, "caliber": ["csi"] * 30,
                "name": ["消费"] * 30, "close": np.linspace(1, 2, 30), "year": [2023] * 30,
                "source": ["test"] * 30, "fetched_at": ["2026-01-01T00:00:00Z"] * 30,
            }
        )
        upsert_year_partition(frame, "research", "board_trend", pk=("trade_date", "board_id"), source="test")
        removed = prune_after("board_trend", "research", "trade_date", dates[-6])
        assert removed == 5
        left = read_dataset("board_trend", "research", date_col="trade_date")
        assert left["trade_date"].max() == dates[-6]
