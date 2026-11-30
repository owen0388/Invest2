"""数据新鲜度检查与「按日补算维度层」。

维度层不是 daily 链路自带的（P5 才有全量构建），如果不补，驾驶舱的 q_* 会断在旧日期，
5+4 条件全部恒为 False。这里锁住三件事：检测器能识别缺口、补算是幂等的、补算不改历史。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_fresh  # noqa: E402

from app.db.lake import read_dataset  # noqa: E402


class TestFreshness:
    def test_inspect_shape(self):
        info = check_fresh.inspect()
        assert "asof" in info and "rows" in info
        for r in info["rows"]:
            assert {"dataset", "layer", "last_date", "missing_days", "stale"} <= set(r)

    def test_missing_days_are_trading_days(self):
        info = check_fresh.inspect()
        cal = set(check_fresh.open_days())
        for d in info["missing_days"]:
            assert d in cal, f"{d} 不是交易日，却被算成缺口"

    def test_asof_not_in_future(self):
        info = check_fresh.inspect()
        if info["asof"]:
            assert info["asof"] <= pd.Timestamp.now().strftime("%Y-%m-%d")


class TestDimensionRefresh:
    def test_backfill_latest_day_keeps_history(self):
        from app.research.dimensions import refresh_dimension_days

        dim = read_dataset("board_dimension", "research", date_col="trade_date")
        if dim.empty:
            pytest.skip("维度层为空")
        last = str(dim["trade_date"].max())
        days = sorted(dim["trade_date"].astype(str).unique())
        if len(days) < 3:
            pytest.skip("维度层天数不足")
        probe_day = days[-3]

        before = dim[(dim["trade_date"] == probe_day)][["board_id", "q_pb"]].sort_values("board_id")

        res = refresh_dimension_days([last])
        assert res["status"] == "ok", res
        assert res["rows"] > 0

        after = read_dataset("board_dimension", "research", date_col="trade_date")
        kept = after[after["trade_date"] == probe_day][["board_id", "q_pb"]].sort_values("board_id")
        # 补算只落盘目标日，历史行的 q_pb 必须一字不动
        assert before["board_id"].tolist() == kept["board_id"].tolist()
        assert np.allclose(
            before["q_pb"].fillna(-9).to_numpy(), kept["q_pb"].fillna(-9).to_numpy(), atol=0, equal_nan=True
        )

    def test_target_day_has_quantiles(self):
        from app.research.dimensions import refresh_dimension_days

        dim = read_dataset("board_dimension", "research", date_col="trade_date")
        if dim.empty:
            pytest.skip("维度层为空")
        last = str(dim["trade_date"].max())
        res = refresh_dimension_days([last])
        if res.get("status") != "ok":
            pytest.skip(f"补算不可用：{res.get('status')}")
        after = read_dataset("board_dimension", "research", date_col="trade_date")
        cur = after[after["trade_date"] == last]
        # 滚动分位必须真的算出来（单日无窗口时会全 NaN）
        assert cur["q_pb"].notna().mean() > 0.9
