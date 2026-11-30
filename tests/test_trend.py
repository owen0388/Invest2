"""板块趋势计算测试：均线、动量、超额、回撤的口径正确性。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db.lake import read_dataset, upsert_dimension, upsert_year_partition
from app.research.boards import Board, persist_registry
from app.research.trend import compute_board_trend

START = "2020-01-02"


def _seed_common() -> tuple[list[str], np.ndarray, dict[str, np.ndarray]]:
    dates = pd.bdate_range("2019-06-03", periods=160).strftime("%Y-%m-%d").tolist()
    close = 1000.0 * (1.0 + np.linspace(0, 0.2, len(dates)))  # 单调上涨 20%
    frame = pd.DataFrame(
        {
            "ts_code": ["801780.SI"] * len(dates),
            "trade_date": dates,
            "close": close,
            "amount": np.linspace(1e6, 2e6, len(dates)),
            "year": [int(d[:4]) for d in dates],
            "instrument_id": ["sw:SW:801780"] * len(dates),
            "source": ["test"] * len(dates),
            "fetched_at": ["2026-01-01T00:00:00Z"] * len(dates),
        }
    )
    upsert_year_partition(frame, "normalized", "sw_daily", pk=("trade_date", "ts_code"), source="test")

    bench_rows = []
    bench_close: dict[str, np.ndarray] = {}
    for code, growth in (("000300.SH", 0.10), ("000985.CSI", 0.15)):
        bclose = 4000.0 * (1.0 + np.linspace(0, growth, len(dates)))
        bench_close[code] = bclose
        bench_rows.append(
            pd.DataFrame(
                {
                    "ts_code": [code] * len(dates),
                    "trade_date": dates,
                    "close": bclose,
                    "year": [int(d[:4]) for d in dates],
                    "instrument_id": [f"index:{code}"] * len(dates),
                    "source": ["test"] * len(dates),
                    "fetched_at": ["2026-01-01T00:00:00Z"] * len(dates),
                }
            )
        )
    upsert_year_partition(
        pd.concat(bench_rows, ignore_index=True), "normalized", "index_daily",
        pk=("trade_date", "ts_code"), source="test",
    )

    persist_registry(
        [
            Board(
                board_id="sw:801780.SI",
                caliber="sw",
                name="银行",
                level="L1",
                index_code="801780.SI",
                price_source="official",
                member_caliber="sw_snapshot",
                member_count=42,
                source="test",
            )
        ]
    )
    return dates, close, bench_close


class TestBoardTrend:
    def test_first_day_indicators_complete(self, p1_env):
        _seed_common()
        result = compute_board_trend(start=START)
        assert result["status"] == "ok"
        assert result["boards"] == 1
        assert result["first_day_complete_ratio"] == 1.0, "2020-01-02 的核心指标必须齐全"

    def test_ma_and_return_match_manual_calc(self, p1_env):
        dates, close, bench = _seed_common()
        compute_board_trend(start=START)
        df = read_dataset("board_trend", "research", date_col="trade_date")
        row = df[df["trade_date"] == START].iloc[0]
        idx = dates.index(START)

        assert row["ma20"] == pytest.approx(float(np.mean(close[idx - 19: idx + 1])), rel=1e-9)
        assert row["ma60"] == pytest.approx(float(np.mean(close[idx - 59: idx + 1])), rel=1e-9)
        assert row["ret20"] == pytest.approx(float(close[idx] / close[idx - 20] - 1), rel=1e-9)
        assert row["ma_align"] == "bull", "单调上涨应判定为多头排列"

    def test_excess_uses_two_separate_benchmarks(self, p1_env):
        dates, close, bench = _seed_common()
        compute_board_trend(start=START)
        df = read_dataset("board_trend", "research", date_col="trade_date")
        row = df[df["trade_date"] == START].iloc[0]
        idx = dates.index(START)
        board_ret = float(close[idx] / close[idx - 20] - 1)

        # 两个基准走势不同 -> 两条超额必须不同，且分别等于 board_ret - bench_ret
        assert row["excess_000300_20"] != row["excess_000985_20"]
        bench_ret_300 = float(bench["000300.SH"][idx] / bench["000300.SH"][idx - 20] - 1)
        bench_ret_985 = float(bench["000985.CSI"][idx] / bench["000985.CSI"][idx - 20] - 1)
        assert row["excess_000300_20"] == pytest.approx(board_ret - bench_ret_300, abs=1e-9)
        assert row["excess_000985_20"] == pytest.approx(board_ret - bench_ret_985, abs=1e-9)

    def test_price_source_is_official(self, p1_env):
        _seed_common()
        result = compute_board_trend(start=START)
        assert result["synthetic_boards"] == []
        df = read_dataset("board_trend", "research", date_col="trade_date")
        assert set(df["price_source"]) == {"official"}

    def test_drawdown_never_positive(self, p1_env):
        _seed_common()
        compute_board_trend(start=START)
        df = read_dataset("board_trend", "research", date_col="trade_date")
        assert (df["drawdown60"].dropna() <= 1e-12).all()
