"""板块广度测试：ST/退市剔除、双口径隔离、上界标注。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db.lake import read_dataset, upsert_dimension, upsert_year_partition
from app.db.sqlite import session_scope
from app.research.boards import Board, persist_registry
from app.research.breadth import compute_breadth

DATES = pd.bdate_range("2019-10-01", periods=70).strftime("%Y-%m-%d").tolist()
CHECK_DAY = DATES[-1]


def _seed_calendar(dates: list[str]) -> None:
    frame = pd.DataFrame(
        {
            "exchange": ["SSE"] * len(dates),
            "cal_date": dates,
            "is_open": [1] * len(dates),
            "pretrade_date": [None] + dates[:-1],
            "year": [int(d[:4]) for d in dates],
            "source": ["test"] * len(dates),
            "fetched_at": ["2026-01-01T00:00:00Z"] * len(dates),
        }
    )
    upsert_year_partition(frame, "normalized", "trade_cal", pk=("cal_date", "exchange"), source="test")


def _seed_prices(codes: list[str], drift: float = 0.002) -> None:
    rows = []
    for i, code in enumerate(codes):
        close = 10.0 * np.cumprod(np.full(len(DATES), 1 + drift * (i + 1)))
        rows.append(
            pd.DataFrame(
                {
                    "ts_code": [code] * len(DATES),
                    "trade_date": DATES,
                    "close": close,
                    "adj_factor": [1.0] * len(DATES),
                    "close_bwd": close,
                    "year": [int(d[:4]) for d in DATES],
                    "instrument_id": [f"stock:SSE:{code[:6]}"] * len(DATES),
                    "source": ["test"] * len(DATES),
                    "fetched_at": ["2026-01-01T00:00:00Z"] * len(DATES),
                }
            )
        )
    upsert_year_partition(
        pd.concat(rows, ignore_index=True), "normalized", "stock_daily_bwd",
        pk=("trade_date", "ts_code"), source="test",
    )


def _seed_members() -> None:
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600001.SH", "600002.SH"],
            "l1_code": ["801780.SI"] * 3,
            "l1_name": ["银行"] * 3,
            "name": ["甲", "乙", "丙"],
            "in_date": ["2019-01-02"] * 3,
            "out_date": [None] * 3,
            "is_new": ["Y"] * 3,
            "year": [0] * 3,
            "instrument_id": ["stock:SSE:600000", "stock:SSE:600001", "stock:SSE:600002"],
            "source": ["test"] * 3,
            "fetched_at": ["2026-01-01T00:00:00Z"] * 3,
        }
    )
    upsert_dimension(frame, "normalized", "sw_member_raw", pk=("ts_code",), source="test")


def _seed_st_and_delist() -> None:
    with session_scope() as session:
        from app.db.models import DelistInfo, StInterval

        session.add(
            StInterval(
                ts_code="600001.SH", instrument_id="stock:SSE:600001", name="ST乙", is_st=True,
                start_date="2019-12-01", end_date="unknown", ann_date="2019-11-29", source="test",
            )
        )
        session.add(
            DelistInfo(
                ts_code="600002.SH", instrument_id="stock:SSE:600002", name="丙",
                list_date="2010-01-04", delist_date="2019-12-16", method="last_daily_trade_date", source="test",
            )
        )


class TestSwBreadth:
    def test_st_and_delisted_are_excluded(self, p1_env):
        _seed_calendar(DATES)
        _seed_members()
        _seed_prices(["600000.SH", "600001.SH", "600002.SH"])
        _seed_st_and_delist()
        persist_registry(
            [Board(board_id="sw:801780.SI", caliber="sw", name="银行", level="L1",
                   index_code="801780.SI", price_source="official", member_caliber="sw_snapshot", source="test")]
        )

        compute_breadth("sw_upper_bound", start=DATES[0], end=CHECK_DAY)
        df = read_dataset("board_breadth", "research", date_col="trade_date")
        row = df[(df["trade_date"] == CHECK_DAY) & (df["board_id"] == "sw:801780.SI")].iloc[0]

        assert row["raw_member_count"] == 3, "原始成员应为 3 只"
        assert row["valid_member_count"] == 1, "ST 与已退市必须剔除，只剩 600000"
        assert row["caliber"] == "sw_upper_bound"
        assert bool(row["upper_bound"]) is True

    def test_up_ratio_only_counts_valid_members(self, p1_env):
        _seed_calendar(DATES)
        _seed_members()
        _seed_prices(["600000.SH", "600001.SH", "600002.SH"], drift=0.002)
        _seed_st_and_delist()
        persist_registry(
            [Board(board_id="sw:801780.SI", caliber="sw", name="银行", level="L1",
                   index_code="801780.SI", price_source="official", member_caliber="sw_snapshot", source="test")]
        )
        compute_breadth("sw_upper_bound", start=DATES[0], end=CHECK_DAY)
        df = read_dataset("board_breadth", "research", date_col="trade_date")
        row = df[(df["trade_date"] == CHECK_DAY)].iloc[0]
        # 唯一有效成员 600000 每日上涨 -> 上涨占比 100%
        assert row["up_ratio"] == pytest.approx(1.0)

    def test_upper_bound_flag_is_derived_not_hardcoded(self, p1_env):
        _seed_calendar(DATES)
        _seed_members()
        _seed_prices(["600000.SH"])
        persist_registry(
            [Board(board_id="sw:801780.SI", caliber="sw", name="银行", level="L1",
                   index_code="801780.SI", price_source="official", member_caliber="sw_snapshot", source="test")]
        )
        compute_breadth("sw_upper_bound", start=DATES[-5], end=CHECK_DAY)
        df = read_dataset("board_breadth", "research", date_col="trade_date")
        assert set(df["upper_bound"].unique()) == {True}
        assert set(df["caliber"].unique()) == {"sw_upper_bound"}


class TestCsiBreadth:
    def test_caliber_is_exact_and_not_upper_bound(self, p1_env):
        _seed_calendar(DATES)
        _seed_prices(["600000.SH", "600001.SH"])
        weights = pd.DataFrame(
            {
                "ts_code": ["000932.SH", "000932.SH", "000932.SH", "000932.SH"],
                "index_code": ["000932.SH"] * 4,
                "con_code": ["600000.SH", "600001.SH", "600000.SH", "600001.SH"],
                "trade_date": [DATES[0]] * 2 + [DATES[-10]] * 2,
                "weight": [50.0, 50.0, 55.0, 45.0],
                "year": [2019] * 4,
                "instrument_id": ["index:SSE:000932"] * 4,
                "source": ["test"] * 4,
                "fetched_at": ["2026-01-01T00:00:00Z"] * 4,
            }
        )
        upsert_year_partition(
            weights, "normalized", "csi_industry_weight",
            pk=("trade_date", "index_code", "con_code"), source="test",
        )
        persist_registry(
            [Board(board_id="csi:000932.SH", caliber="csi", name="消费", level="L1",
                   index_code="000932.SH", price_source="official", member_caliber="csi_exact", source="test")]
        )
        compute_breadth("csi_exact", start=DATES[0], end=CHECK_DAY)
        df = read_dataset("board_breadth", "research", date_col="trade_date")
        csi = df[df["caliber"] == "csi_exact"]
        assert not csi.empty
        assert set(csi["upper_bound"].unique()) == {False}
        assert csi["valid_member_count"].max() == 2
        # 中证口径不做 ST/退市过滤以外的剔除，成员数与权重截面一致
        assert csi["raw_member_count"].max() == 2

    def test_two_calibers_never_mix_on_same_day(self, p1_env):
        _seed_calendar(DATES)
        _seed_members()
        _seed_prices(["600000.SH", "600001.SH", "600002.SH"])
        weights = pd.DataFrame(
            {
                "ts_code": ["000932.SH"], "index_code": ["000932.SH"], "con_code": ["600000.SH"],
                "trade_date": [DATES[0]], "weight": [100.0], "year": [2019],
                "instrument_id": ["index:SSE:000932"], "source": ["test"],
                "fetched_at": ["2026-01-01T00:00:00Z"],
            }
        )
        upsert_year_partition(weights, "normalized", "csi_industry_weight",
                              pk=("trade_date", "index_code", "con_code"), source="test")
        persist_registry(
            [
                Board(board_id="sw:801780.SI", caliber="sw", name="银行", level="L1",
                      index_code="801780.SI", price_source="official", member_caliber="sw_snapshot", source="test"),
                Board(board_id="csi:000932.SH", caliber="csi", name="消费", level="L1",
                      index_code="000932.SH", price_source="official", member_caliber="csi_exact", source="test"),
            ]
        )
        compute_breadth("sw_upper_bound", start=DATES[-5], end=CHECK_DAY)
        compute_breadth("csi_exact", start=DATES[-5], end=CHECK_DAY)
        df = read_dataset("board_breadth", "research", date_col="trade_date")
        # 同一交易日下，两套口径并存且板块集合不相交
        day = df[df["trade_date"] == CHECK_DAY]
        by_caliber = day.groupby("caliber")["board_id"].apply(set).to_dict()
        assert set(by_caliber) == {"sw_upper_bound", "csi_exact"}
        assert by_caliber["sw_upper_bound"].isdisjoint(by_caliber["csi_exact"])
