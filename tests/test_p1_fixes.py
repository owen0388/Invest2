"""P1 策略优化与性能瓶颈修复回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest


# ------------------------------------------------------------------ P1-1
class TestP1WBufferAndCockpit:
    def test_pool_cutoffs_scales_proportionally_for_large_pools(self):
        from app.p8.rules import pool_cutoffs

        assert pool_cutoffs(10) == (2, 5)
        assert pool_cutoffs(15) == (2, 5)
        assert pool_cutoffs(31) == (6, 16)
        assert pool_cutoffs(124) == (25, 62)

    def test_radar_isolates_caliber_and_level(self, monkeypatch):
        from app.p8 import api, views

        con = duckdb.connect(":memory:")
        board_df = pd.DataFrame([
            {"trade_date": "2026-11-30", "board_id": "CSI_1", "caliber": "csi_exact", "level": "L1",
             "pool_rank": 1, "zone_status": "Top2 进场区", "cash_slot_share": 0.0, "executable": True},
            {"trade_date": "2026-11-30", "board_id": "SW_1", "caliber": "sw_upper_bound", "level": "L2",
             "pool_rank": 1, "zone_status": "Top2 进场区", "cash_slot_share": 0.0, "executable": True},
        ])
        con.register("v_board_rank", board_df)
        monkeypatch.setattr(views, "table_exists", lambda name: name == "v_board_rank")
        monkeypatch.setattr(views, "query", lambda sql, params=None: con.execute(sql, params or []).df())
        monkeypatch.setattr("app.p8.rules.latest_period", lambda anchor: {})

        res = api.radar(caliber="csi_exact", level="L1")
        assert res["total_boards"] == 1
        assert [r["board_id"] for r in res["zones"]["entry"]] == ["CSI_1"]
        con.close()

    def test_cockpit_hysteresis_prevents_boundary_flicker(self):
        from app.p8.cockpit import evaluate

        base = {
            "style": "cyclical",
            "q_pb": 0.24,           # 略高于 0.20 进场线，但在 0.28 退出缓冲内
            "q_amt_share": 0.28,    # 略高于 0.25 进场线，但在 0.30 退出缓冲内
            "close_over_ma20": False,
            "ma20_rising": False,
            "close": 99.0,
            "ma20": 100.0,          # -1.0%，未跌破 -1.5% 退出线
        }
        fresh = evaluate(base)
        assert fresh["cond_val_low"] is False
        assert fresh["cond_crowd_low"] is False
        assert fresh["cond_trend_turn"] is False

        held = evaluate(base, prev_state={
            "cond_val_low": True,
            "cond_crowd_low": True,
            "cond_trend_turn": True,
        })
        assert held["cond_val_low"] is True
        assert held["cond_crowd_low"] is True
        assert held["cond_trend_turn"] is True

        # 跌破缓冲带后退出
        broken = evaluate({**base, "q_pb": 0.30, "close": 98.0}, prev_state={
            "cond_val_low": True, "cond_trend_turn": True,
        })
        assert broken["cond_val_low"] is False
        assert broken["cond_trend_turn"] is False

    def test_cockpit_quantile_uses_rolling_250_window(self):
        from app.p8.cockpit import _expanding_pct

        # 第 0 天放一个极端高点，300 天后应已滑出 250 日窗口
        s = pd.Series([1000.0] + [1.0] * 298 + [2.0])
        pct = _expanding_pct(s)
        assert pct.iloc[-1] == pytest.approx(1.0)


# ------------------------------------------------------------------ P1-2
class TestP1CompositeAndDiagnostics:
    def test_mad_winsorize_clips_outlier_on_narrow_section(self):
        from app.research.composite import _winsorize_mad

        mat = np.array([[1.0], [1.1], [0.9], [1.05], [0.95], [1.02], [0.98], [1.01], [0.99], [50.0]])
        clipped = _winsorize_mad(mat, n_mad=3.5)
        assert clipped[-1, 0] < 2.0
        assert clipped[0, 0] == pytest.approx(1.0)

    def test_composite_tolerate_missing_keeps_partial_rows(self):
        from app.research.composite import build_composite

        rows = []
        for i in range(6):
            rows.append({
                "trade_date": "2024-01-02",
                "board_id": f"B{i}",
                "caliber": "csi_exact",
                "level": "L1",
                "name": f"B{i}",
                "q_ret20": np.nan if i == 0 else float(i) / 6.0,
                "q_ret60": float(i + 1) / 7.0,
                "q_up": float(i + 1) / 8.0,
            })
        panel = pd.DataFrame(rows)
        adm = {"passed": ["q_ret20", "q_ret60", "q_up"]}

        strict = build_composite(panel, adm, persist=False)
        assert strict["rows"] == 5

        tolerant = build_composite(panel, adm, persist=False, tolerate_missing=True, winsorize_mad=3.5)
        assert tolerant["rows"] == 6

    def test_p6_diag_supports_caliber_filter_and_monthly_wilson(self, monkeypatch):
        from app.research import p6_diag

        dates = pd.date_range("2020-01-02", periods=60, freq="B").strftime("%Y-%m-%d").tolist()
        rows = []
        for b, cal in (("CSI_1", "csi_exact"), ("SW_1", "sw_upper_bound")):
            for d in dates:
                rows.append({
                    "board_id": b, "caliber": cal, "level": "L1", "trade_date": d,
                    "q_ret20": 0.95, "q_ret60": 0.5, "q_up": 0.5, "q_nh20": 0.5, "q_a60": 0.5,
                    "excess_000300_20": 0.02 if cal == "csi_exact" else -0.02,
                })
        panel = pd.DataFrame(rows)
        monkeypatch.setattr(p6_diag, "build_p6_panel", lambda clip_is=True: (panel.copy(), {"status": "ok"}))

        res = p6_diag.compute_p6_diagnostics(persist=False, caliber="csi_exact", level="L1", use_monthly_wilson=True)
        assert res["status"] == "ok"
        assert res["rows"] > 0


# ------------------------------------------------------------------ P1-3
class TestP1CloudApiAndDuckDB:
    def test_duckdb_memory_limit_and_records_serialization(self):
        from app.p8 import views

        con = views.connect()
        try:
            mem = con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
            assert "192" in str(mem) or "183" in str(mem)
        finally:
            con.close()

        df = pd.DataFrame({
            "a": [1.0, np.nan, np.inf, -np.inf],
            "b": [1, 2, 3, 4],
            "c": [True, False, True, False],
            "d": ["x", None, "y", "z"],
        })
        recs = views.records(df)
        assert recs[0] == {"a": 1.0, "b": 1, "c": True, "d": "x"}
        assert recs[1]["a"] is None and recs[1]["d"] is None
        assert recs[2]["a"] is None and recs[3]["a"] is None

    def test_cockpit_stats_reads_precomputed_json_directly(self, tmp_path: Path, monkeypatch):
        from app.p8 import api, views, zone_shadow

        findings = tmp_path / "findings"
        findings.mkdir(parents=True)
        precomputed = {"status": "accumulating", "days": 5, "samples": 10, "zones": []}
        (findings / "p8_zone_shadow_stats.json").write_text(
            json.dumps(precomputed), encoding="utf-8"
        )
        monkeypatch.setattr(api, "layer_dir", lambda layer: findings)
        monkeypatch.setattr(views, "table_exists", lambda name: False)
        monkeypatch.setattr(
            zone_shadow, "stats",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not recompute when JSON is fresh")),
        )

        res = api.cockpit_stats()
        assert res["shadow"]["days"] == 5
        assert res["shadow"]["samples"] == 10


# ------------------------------------------------------------------ P1-4
class TestP1IncrementalFetch:
    def test_ts_code_and_index_daily_respect_context_date_range(self):
        from app.sync.datasets import SyncContext, _fetch_index_daily, _fetch_ts_code

        seen: list[tuple[str, dict]] = []

        class FakeResp:
            ok = True
            rows = 0
            status = "ok"

            def to_frame(self):
                return pd.DataFrame()

            def short_msg(self, n):
                return ""

        class FakeClient:
            def call(self, api_name, params):
                seen.append((api_name, dict(params)))
                return FakeResp()

        ctx_inc = SyncContext(
            client=FakeClient(), instrument_map={}, fetched_at="2026-11-30T00:00:00Z",
            start_date="2026-11-30", end_date="2026-11-30",
        )
        _fetch_ts_code("sw_daily", "20190601", "20271231")(ctx_inc, "801010.SI")
        _fetch_index_daily(ctx_inc, "000300.SH")

        assert seen[0] == ("sw_daily", {"ts_code": "801010.SI", "start_date": "20261130", "end_date": "20261130"})
        assert seen[1] == ("index_daily", {"ts_code": "000300.SH", "start_date": "20261130", "end_date": "20261130"})

        # 未传区间时回退默认全历史
        ctx_full = SyncContext(client=FakeClient(), instrument_map={}, fetched_at="2026-11-30T00:00:00Z")
        _fetch_ts_code("sw_daily", "20190601", "20271231")(ctx_full, "801010.SI")
        assert seen[2][1]["start_date"] == "20190601"
