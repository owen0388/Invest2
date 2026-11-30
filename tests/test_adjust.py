"""复权口径测试：close_bwd 物理固化 + close_fwd 动态视图。"""

from __future__ import annotations

import pandas as pd
import pytest

from app.db.lake import read_dataset, upsert_year_partition
from app.research.adjust import ensure_views, materialize_close_bwd

DATES = ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07", "2020-01-08"]


def _seed(close_a: list[float], adj_a: list[float]) -> None:
    daily = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * len(DATES) + ["000001.SZ"] * len(DATES),
            "trade_date": DATES * 2,
            "close": close_a + [10.0] * len(DATES),
            "year": [2020] * len(DATES) * 2,
            "instrument_id": ["stock:SSE:600000"] * len(DATES) + ["stock:SZSE:000001"] * len(DATES),
            "source": ["test"] * len(DATES) * 2,
            "fetched_at": ["2026-01-01T00:00:00Z"] * len(DATES) * 2,
        }
    )
    adj = pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * len(DATES) + ["000001.SZ"] * len(DATES),
            "trade_date": DATES * 2,
            "adj_factor": adj_a + [1.0] * len(DATES),
            "year": [2020] * len(DATES) * 2,
            "instrument_id": ["stock:SSE:600000"] * len(DATES) + ["stock:SZSE:000001"] * len(DATES),
            "source": ["test"] * len(DATES) * 2,
            "fetched_at": ["2026-01-01T00:00:00Z"] * len(DATES) * 2,
        }
    )
    upsert_year_partition(daily, "normalized", "stock_daily", pk=("trade_date", "ts_code"), source="test")
    upsert_year_partition(adj, "normalized", "stock_adj_factor", pk=("trade_date", "ts_code"), source="test")


class TestCloseBwd:
    def test_materializes_close_times_factor(self, p1_env):
        # 第 3 天发生 2:1 拆股：原始价从 20 掉到 10，因子从 1 变 2
        _seed([10.0, 11.0, 20.0, 10.0, 10.5], [1.0, 1.0, 1.0, 2.0, 2.0])
        result = materialize_close_bwd()
        assert result["status"] == "ok"
        assert result["rows"] == 10

        df = read_dataset("stock_daily_bwd", "normalized", date_col="trade_date")
        row = df[(df["ts_code"] == "600000.SH") & (df["trade_date"] == "2020-01-07")].iloc[0]
        assert row["adj_factor"] == 2.0
        assert row["close_bwd"] == pytest.approx(20.0), "10 × 2 = 20，除权缺口被抵消"

    def test_rerun_is_idempotent(self, p1_env):
        _seed([10.0, 11.0, 20.0, 10.0, 10.5], [1.0, 1.0, 1.0, 2.0, 2.0])
        materialize_close_bwd()
        first = read_dataset("stock_daily_bwd", "normalized", date_col="trade_date").drop(columns=["fetched_at"])
        materialize_close_bwd()
        second = read_dataset("stock_daily_bwd", "normalized", date_col="trade_date").drop(columns=["fetched_at"])
        pd.testing.assert_frame_equal(
            first.sort_values(["trade_date", "ts_code"]).reset_index(drop=True),
            second.sort_values(["trade_date", "ts_code"]).reset_index(drop=True),
            check_dtype=False,
        )

    def test_missing_factor_falls_back_to_one(self, p1_env):
        daily = pd.DataFrame(
            {
                "ts_code": ["600000.SH"], "trade_date": ["2020-01-02"], "close": [8.0], "year": [2020],
                "instrument_id": ["stock:SSE:600000"], "source": ["test"], "fetched_at": ["2026-01-01T00:00:00Z"],
            }
        )
        upsert_year_partition(daily, "normalized", "stock_daily", pk=("trade_date", "ts_code"), source="test")
        # 只给另一只股票复权因子，使 600000 命中「因子缺失」分支
        adj = pd.DataFrame(
            {
                "ts_code": ["000001.SZ"], "trade_date": ["2020-01-02"], "adj_factor": [1.5], "year": [2020],
                "instrument_id": ["stock:SZSE:000001"], "source": ["test"], "fetched_at": ["2026-01-01T00:00:00Z"],
            }
        )
        upsert_year_partition(adj, "normalized", "stock_adj_factor", pk=("trade_date", "ts_code"), source="test")
        result = materialize_close_bwd()
        assert result["missing_adj_rows"] == 1
        df = read_dataset("stock_daily_bwd", "normalized", date_col="trade_date")
        assert df.iloc[0]["close_bwd"] == pytest.approx(8.0)


class TestForwardView:
    def test_fwd_equals_raw_on_latest_day(self, p1_env):
        _seed([10.0, 11.0, 20.0, 10.0, 10.5], [1.0, 1.0, 1.0, 2.0, 2.0])
        materialize_close_bwd()
        ensure_views()

        import duckdb

        from app.db.lake import layer_dir

        con = duckdb.connect(str(layer_dir("research") / "research.duckdb"), read_only=True)
        try:
            df = con.execute("SELECT * FROM v_close_fwd WHERE trade_date = '2020-01-08'").df()
        finally:
            con.close()
        assert not df.empty
        for _, row in df.iterrows():
            assert row["close_fwd"] == pytest.approx(row["close"], rel=1e-9)

    def test_fwd_history_is_rebased_to_latest_factor(self, p1_env):
        _seed([10.0, 11.0, 20.0, 10.0, 10.5], [1.0, 1.0, 1.0, 2.0, 2.0])
        materialize_close_bwd()
        ensure_views()

        import duckdb

        from app.db.lake import layer_dir

        con = duckdb.connect(str(layer_dir("research") / "research.duckdb"), read_only=True)
        try:
            df = con.execute(
                "SELECT trade_date, close, close_fwd FROM v_close_fwd WHERE ts_code='600000.SH' ORDER BY trade_date"
            ).df()
        finally:
            con.close()
        first = df.iloc[0]
        # 最新因子=2，前复权把历史价格整体除以 2
        assert first["close_fwd"] == pytest.approx(first["close"] / 2.0)
        # 后复权序列在拆股日不跳空：10 -> 10.5 连续（原始是 20 -> 10）
        ratio_bwd = df.iloc[-1]["close_fwd"] / df.iloc[-2]["close_fwd"]
        assert ratio_bwd == pytest.approx(10.5 / 10.0, rel=1e-6)
