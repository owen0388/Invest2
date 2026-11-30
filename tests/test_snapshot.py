"""申万成分快照落盘与历史成员近似还原测试。"""

from __future__ import annotations

import pandas as pd
import pytest

from app.db.lake import upsert_dimension
from app.db.sqlite import session_scope
from app.sync.reference import reconstruct_sw_membership, snapshot_sw_members

MEMBERS = [
    {
        "ts_code": "600000.SH", "name": "浦发银行", "l1_code": "801780.SI", "l1_name": "银行",
        "l2_code": "801783.SI", "l2_name": "股份制银行Ⅱ", "l3_code": "857831.SI", "l3_name": "股份制银行Ⅲ",
        "in_date": "2014-02-21", "out_date": None, "is_new": "Y",
    },
    {
        "ts_code": "600519.SH", "name": "贵州茅台", "l1_code": "801120.SI", "l1_name": "食品饮料",
        "l2_code": "801123.SI", "l2_name": "白酒Ⅱ", "l3_code": "857821.SI", "l3_name": "白酒Ⅲ",
        "in_date": "2014-02-21", "out_date": None, "is_new": "Y",
    },
    {
        "ts_code": "300999.SZ", "name": "金龙鱼", "l1_code": "801120.SI", "l1_name": "食品饮料",
        "l2_code": "801126.SI", "l2_name": "食品加工", "l3_code": "857826.SI", "l3_name": "食品加工Ⅲ",
        "in_date": "2023-01-03", "out_date": None, "is_new": "Y",
    },
]


def _seed_members() -> None:
    frame = pd.DataFrame(MEMBERS)
    frame["year"] = 0
    frame["instrument_id"] = frame["ts_code"].map(lambda c: f"stock:{'SSE' if c.endswith('SH') else 'SZSE'}:{c[:6]}")
    frame["source"] = "test.index_member_all"
    frame["fetched_at"] = "2026-01-01T00:00:00Z"
    upsert_dimension(frame, "normalized", "sw_member_raw", pk=("ts_code",), source="test")


class TestSnapshot:
    def test_snapshot_is_idempotent(self, p1_env):
        _seed_members()
        first = snapshot_sw_members("2026-11-24", p1_env.db_path)
        assert first["rows"] == 3
        second = snapshot_sw_members("2026-11-24", p1_env.db_path)
        assert second["rows"] == 3, "同日重跑不得翻倍"
        assert second["snapshot_dates"] == ["2026-11-24"]

        with session_scope(p1_env.db_path) as session:
            from app.db.models import SwMemberSnapshot

            assert session.query(SwMemberSnapshot).count() == 3

    def test_multiple_days_accumulate(self, p1_env):
        _seed_members()
        snapshot_sw_members("2026-11-24", p1_env.db_path)
        result = snapshot_sw_members("2026-11-25", p1_env.db_path)
        assert result["snapshot_dates"] == ["2026-11-24", "2026-11-25"]
        with session_scope(p1_env.db_path) as session:
            from app.db.models import SwMemberSnapshot

            assert session.query(SwMemberSnapshot).count() == 6

    def test_snapshot_records_provenance(self, p1_env):
        _seed_members()
        snapshot_sw_members("2026-11-24", p1_env.db_path)
        with session_scope(p1_env.db_path) as session:
            from app.db.models import SwMemberSnapshot

            row = session.query(SwMemberSnapshot).filter_by(ts_code="600000.SH").one()
            assert row.source == "tushare.index_member_all"
            assert row.in_date == "2014-02-21"
            assert row.is_new == "Y"


class TestMembershipReconstruction:
    def test_in_date_filters_future_listings(self, p1_env):
        _seed_members()
        result = reconstruct_sw_membership(["2020-01-02", "2024-01-02"], p1_env.db_path)
        by_date = {s["date"]: s["members"] for s in result["snapshots"]}
        assert by_date["2020-01-02"] == 2, "2023 年才纳入的金龙鱼不得出现在 2020 截面"
        assert by_date["2024-01-02"] == 3
        assert result["bias"] == "upper_bound"

    def test_delisted_stocks_are_excluded(self, p1_env):
        _seed_members()
        with session_scope(p1_env.db_path) as session:
            from app.db.models import DelistInfo

            session.add(
                DelistInfo(
                    ts_code="600519.SH",
                    instrument_id="stock:SSE:600519",
                    name="贵州茅台",
                    list_date="2001-08-27",
                    delist_date="2022-06-30",
                    method="last_daily_trade_date",
                )
            )
        result = reconstruct_sw_membership(["2024-01-02"], p1_env.db_path)
        assert result["snapshots"][0]["members"] == 2
        assert result["snapshots"][0]["excluded_delisted"] == 1

    def test_recon_rows_written(self, p1_env):
        _seed_members()
        reconstruct_sw_membership(["2020-01-02"], p1_env.db_path)
        with session_scope(p1_env.db_path) as session:
            from app.db.models import SwMembershipRecon

            rows = session.query(SwMembershipRecon).all()
            assert len(rows) == 2
            assert {r.method for r in rows} == {"in_date_delist_filter"}
            assert {r.note for r in rows} == {"upper_bound"}

    def test_rerun_does_not_duplicate(self, p1_env):
        _seed_members()
        reconstruct_sw_membership(["2020-01-02"], p1_env.db_path)
        reconstruct_sw_membership(["2020-01-02"], p1_env.db_path)
        with session_scope(p1_env.db_path) as session:
            from app.db.models import SwMembershipRecon

            assert session.query(SwMembershipRecon).count() == 2
