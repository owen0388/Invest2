"""增量同步幂等性测试：同一交易日重跑，行数与内容必须完全一致。

用 FakeClient 模拟 Tushare 返回，不触网：
* 同一个 trade_date 永远返回同样的 3 行 —— 便于断言「重跑前后一致」；
* 第二次运行应全部命中 ``sync_state=ok`` 而被跳过；
* ``force`` 重跑必须覆盖而非追加。
"""

from __future__ import annotations

import pandas as pd
import pytest

from app.db.lake import read_dataset, upsert_year_partition
from app.providers.tushare_client import TushareResponse
from app.sync.engine import SyncEngine

DATES = ["2020-01-02", "2020-01-03", "2020-01-06"]


class FakeClient:
    """最小 Tushare 替身：daily 返回固定 3 行，其它接口返回空。"""

    def __init__(self):
        self.request_count = 0
        self.calls: list[tuple[str, dict]] = []

    def call(self, api: str, params: dict | None = None, fields: str = "") -> TushareResponse:
        params = params or {}
        self.request_count += 1
        self.calls.append((api, dict(params)))
        if api == "daily":
            date = str(params.get("trade_date"))
            items = [
                ["600000.SH", date, 10.0, 9.9, 1.01],
                ["000001.SZ", date, 12.0, 11.8, 1.69],
                ["300750.SZ", date, 100.0, 99.0, 1.01],
            ]
            return TushareResponse(
                api=api,
                status="ok",
                code=0,
                fields=["ts_code", "trade_date", "close", "pre_close", "pct_chg"],
                items=items,
                elapsed_ms=1,
            )
        return TushareResponse(api=api, status="ok", code=0, fields=[], items=[], elapsed_ms=1)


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


@pytest.fixture()
def engine(p1_env):
    _seed_calendar(DATES)
    return SyncEngine(settings=p1_env, client=FakeClient(), workers=1)


class TestSyncIdempotency:
    def test_first_run_writes_all_days(self, engine):
        summary = engine.run("stock_daily", DATES[0], DATES[-1])
        assert summary.status == "ok"
        assert summary.keys_done == 3
        assert summary.keys_skipped == 0
        df = read_dataset("stock_daily", "normalized")
        assert len(df) == 9
        assert set(df["trade_date"]) == set(DATES)

    def test_second_run_skips_completed_days(self, engine):
        engine.run("stock_daily", DATES[0], DATES[-1])
        calls_first = engine.client.request_count
        summary = engine.run("stock_daily", DATES[0], DATES[-1])
        assert summary.keys_skipped == 3
        assert summary.keys_done == 0
        assert engine.client.request_count == calls_first, "已完成的交易日不得再请求"
        assert len(read_dataset("stock_daily", "normalized")) == 9

    def test_force_rerun_is_byte_identical(self, engine):
        engine.run("stock_daily", DATES[0], DATES[-1])
        before = read_dataset("stock_daily", "normalized").sort_values(["trade_date", "ts_code"]).reset_index(drop=True)

        summary = engine.run("stock_daily", DATES[0], DATES[-1], force=True)
        assert summary.keys_done == 3

        after = read_dataset("stock_daily", "normalized").sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
        assert len(after) == len(before) == 9
        pd.testing.assert_frame_equal(
            before.drop(columns=["fetched_at"]), after.drop(columns=["fetched_at"]), check_dtype=False
        )

    def test_single_day_rerun_does_not_duplicate(self, engine):
        engine.run("stock_daily", DATES[0], DATES[-1])
        engine.run("stock_daily", DATES[1], DATES[1], force=True)
        df = read_dataset("stock_daily", "normalized")
        assert len(df) == 9
        day = df[df["trade_date"] == DATES[1]]
        assert len(day) == 3
        assert day["ts_code"].is_unique

    def test_instrument_id_is_normalized(self, engine):
        engine.run("stock_daily", DATES[0], DATES[-1])
        df = read_dataset("stock_daily", "normalized")
        assert set(df["instrument_id"]) == {"stock:SSE:600000", "stock:SZSE:000001", "stock:SZSE:300750"}
        assert (df["source"] == "tushare.stock_daily").all()
        assert df["fetched_at"].notna().all()

    def test_sync_state_recorded(self, engine, p1_env):
        from app.db.models import QualityGateResult, SyncState
        from app.db.sqlite import session_scope

        summary = engine.run("stock_daily", DATES[0], DATES[-1])
        with session_scope(p1_env.db_path) as session:
            states = session.query(SyncState).filter_by(dataset="stock_daily").all()
            assert len(states) == 3
            assert all(s.status == "ok" for s in states)
            gates = session.query(QualityGateResult).filter_by(run_id=summary.run_id).all()
            assert gates, "每次同步都必须留门禁记录"


class TestFlushAccounting:
    """回归测试：刷新阈值必须按「行数」判断，否则整轮数据只在结尾落盘。

    历史 bug：`buffered = sum(len(chunks))` 统计的是 DataFrame 个数而非行数，
    阈值永远达不到 → 中途不落盘，进程被中断就丢失整轮数据（且状态已标记成功）。
    """

    def test_flush_triggers_mid_run_by_rows(self, p1_env):
        from app.db.lake import upsert_year_partition

        cal = ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"]
        frame = pd.DataFrame(
            {
                "exchange": ["SSE"] * len(cal),
                "cal_date": cal,
                "is_open": [1] * len(cal),
                "pretrade_date": [None] + cal[:-1],
                "year": [2020] * len(cal),
                "source": ["test"] * len(cal),
                "fetched_at": ["2026-01-01T00:00:00Z"] * len(cal),
            }
        )
        upsert_year_partition(frame, "normalized", "trade_cal", pk=("cal_date", "exchange"), source="test")

        engine = SyncEngine(settings=p1_env, client=FakeClient(), workers=1, flush_rows=6)
        flushes: list[int] = []
        original = engine._flush

        def spy(spec, buffers):
            flushes.append(sum(len(f) for fs in buffers.values() for f in fs))
            return original(spec, buffers)

        engine._flush = spy  # type: ignore[method-assign]
        engine.run("stock_daily", cal[0], cal[-1])

        # 4 天 × 3 行 = 12 行，阈值 6 → 至少发生两次刷新（中途 + 收尾）
        assert len(flushes) >= 2, f"阈值未按行数生效，实际刷新次数={len(flushes)}"
        assert len(read_dataset("stock_daily", "normalized")) == 12
