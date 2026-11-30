"""ST 状态区间重建测试（namechange → st_intervals）。"""

from __future__ import annotations

import pandas as pd
import pytest

from app.db.lake import upsert_year_partition
from app.db.sqlite import session_scope
from app.sync.reference import is_st_name, rebuild_st_intervals, st_state_on, strip_market_prefix


def _seed_namechange(rows: list[dict]) -> None:
    frame = pd.DataFrame(rows)
    frame["year"] = frame["start_date"].str[:4].astype(int)
    frame["source"] = "test.namechange"
    frame["fetched_at"] = "2026-01-01T00:00:00Z"
    frame["instrument_id"] = frame["ts_code"].map(lambda c: f"stock:SSE:{c[:6]}")
    upsert_year_partition(
        frame, "normalized", "stock_namechange", pk=("ts_code", "start_date"), source="test"
    )


class TestStNameDetection:
    @pytest.mark.parametrize(
        "name,expected",
        [
            ("ST中安", True),
            ("*ST海核", True),
            ("S*ST天香", True),
            ("SST华塑", True),
            ("XD*ST新亿", True),   # 除息前缀不能掩盖 ST
            ("N中芯", False),
            ("平安银行", False),
            ("贵州茅台", False),
            ("", False),
        ],
    )
    def test_is_st(self, name, expected):
        assert is_st_name(name) is expected

    def test_strip_prefix_is_idempotent(self):
        assert strip_market_prefix("XDXD*ST测试") == "*ST测试"
        assert strip_market_prefix("平安银行") == "平安银行"


class TestRebuildIntervals:
    def test_builds_and_merges_intervals(self, p1_env):
        _seed_namechange(
            [
                {"ts_code": "600001.SH", "name": "某科技", "start_date": "2019-06-03",
                 "end_date": "2019-07-01", "ann_date": "2019-06-28"},
                {"ts_code": "600001.SH", "name": "ST某科技", "start_date": "2019-07-01",
                 "end_date": "2020-05-06", "ann_date": "2019-06-28"},
                {"ts_code": "600001.SH", "name": "*ST某科技", "start_date": "2020-05-06",
                 "end_date": "2021-04-30", "ann_date": "2020-04-30"},
                {"ts_code": "600001.SH", "name": "某科技", "start_date": "2021-04-30",
                 "end_date": None, "ann_date": "2021-04-28"},
                {"ts_code": "600002.SH", "name": "正常公司", "start_date": "2019-06-03",
                 "end_date": None, "ann_date": None},
            ]
        )
        result = rebuild_st_intervals(p1_env.db_path)
        assert result["status"] == "ok"
        assert result["st_stocks"] == 1
        # ST 与 *ST 相邻且同状态 -> 合并为 1 段
        assert result["st_intervals"] == 1

        with session_scope(p1_env.db_path) as session:
            from app.db.models import StInterval

            intervals = session.query(StInterval).filter_by(ts_code="600001.SH").order_by(StInterval.start_date).all()
            assert [i.is_st for i in intervals] == [False, True, False]
            assert intervals[1].start_date == "2019-07-01"
            assert intervals[1].end_date == "2021-04-30"

    def test_state_lookup_on_date(self, p1_env):
        _seed_namechange(
            [
                {"ts_code": "600003.SH", "name": "ST测试", "start_date": "2020-01-02",
                 "end_date": "2021-01-02", "ann_date": "2019-12-31"},
                {"ts_code": "600003.SH", "name": "测试股份", "start_date": "2021-01-02",
                 "end_date": None, "ann_date": "2020-12-31"},
            ]
        )
        rebuild_st_intervals(p1_env.db_path)
        with session_scope(p1_env.db_path) as session:
            from app.db.models import StInterval

            rows = session.query(StInterval).filter_by(ts_code="600003.SH").all()
            frame = pd.DataFrame([{"ts_code": r.ts_code, "is_st": r.is_st, "start_date": r.start_date,
                                   "end_date": r.end_date} for r in rows])
        assert st_state_on(frame, "600003.SH", "2020-06-30") is True
        assert st_state_on(frame, "600003.SH", "2021-06-30") is False
        assert st_state_on(frame, "600003.SH", "2019-12-31") is False

    def test_open_interval_uses_next_change(self, p1_env):
        _seed_namechange(
            [
                {"ts_code": "600004.SH", "name": "ST测试B", "start_date": "2019-08-01",
                 "end_date": None, "ann_date": "2019-07-30"},
                {"ts_code": "600004.SH", "name": "测试B", "start_date": "2020-09-01",
                 "end_date": None, "ann_date": "2020-08-30"},
            ]
        )
        rebuild_st_intervals(p1_env.db_path)
        with session_scope(p1_env.db_path) as session:
            from app.db.models import StInterval

            first = (
                session.query(StInterval)
                .filter_by(ts_code="600004.SH", is_st=True)
                .one()
            )
            assert first.end_date == "2020-09-01", "开放区间应被下一次更名截断"

    def test_no_data_returns_status(self, p1_env):
        assert rebuild_st_intervals(p1_env.db_path)["status"] == "no_data"
