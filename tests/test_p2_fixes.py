"""P2 完备性与风控加固回归测试。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


# ------------------------------------------------------------------ P2-1
class TestP2RiskAndPremium:
    def test_etf_premium_adjusts_lagging_nav_across_split(self):
        from app.p8.snapshot import compute_etf_premium

        # 净值滞后一天且当日 1 拆 2（adj_factor 1.0 -> 2.0，收盘价 2.0 -> 1.0）
        prem = compute_etf_premium(
            close_day=1.0, unit_nav=2.0, nav_date="2026-11-27", day="2026-11-30",
            adj_day=2.0, adj_nav=1.0,
        )
        assert prem == pytest.approx(0.0)

        # 滞后且缺少复权因子时返回 None，避免误报极端折溢价
        assert compute_etf_premium(
            close_day=1.0, unit_nav=2.0, nav_date="2026-11-27", day="2026-11-30",
            adj_day=None, adj_nav=None,
        ) is None

    def test_cockpit_tightens_right_zone_in_bear_market(self):
        from app.p8.cockpit import ZONE_EDGE, ZONE_RIGHT, evaluate

        # 刚好满足 3/5 (60%) 机会条件：正常市场进右侧机会区，熊市降为临界观察区
        m = {
            "style": "cyclical",
            "q_pb": 0.15,
            "q_amt_share": 0.50,
            "close_over_ma20": True,
            "ma20_rising": True,
            "above_ma20_ratio": 0.55,
            "q_mf": 0.40,
        }
        assert evaluate(m)["zone_label"] == ZONE_RIGHT
        assert evaluate(m, market_state="trend_bear")["zone_label"] == ZONE_EDGE

    def test_drawdown_breaker_reduces_max_drawdown(self):
        from app.research.turnover_diag import apply_drawdown_breaker

        rets = np.array([-0.08, -0.08, -0.10, 0.05, 0.15, 0.10])
        adj, info = apply_drawdown_breaker(rets, trigger_dd=-0.12, release_dd=-0.06, reduced_exposure=0.5)
        assert info["trigger_events"] >= 1
        assert info["triggered_periods"] >= 1
        assert info["max_dd_after"] > info["max_dd_before"]


# ------------------------------------------------------------------ P2-2
class TestP2MetaAndSpaSecurity:
    def test_meta_status_includes_oos_label(self, monkeypatch):
        from app.p8 import api, views

        monkeypatch.setattr(views, "table_exists", lambda name: name == "v_board_rank")
        monkeypatch.setattr(
            views, "query",
            lambda sql, params=None: pd.DataFrame([{"d": "2026-11-30", "n": 10}]),
        )
        res = api.meta_status()
        assert res["anchor_date"] == "2026-11-30"
        assert "oos_label" in res
        assert "LIVE" in str(res["oos_label"]) or "前瞻" in str(res["oos_label"])

    def test_serve_p8_registers_cockpit_routes(self):
        import sys
        from pathlib import Path

        scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import serve_p8

        routes = serve_p8._routes()
        assert "/api/cockpit" in routes
        assert "/api/cockpit/stats" in routes


# ------------------------------------------------------------------ P2-3
class TestP2StIntervalsAndCircuitBreaker:
    def test_st_flags_truncates_open_end_date_on_removal(self, monkeypatch):
        from app.research import roles

        nc = pd.DataFrame([
            # 2023-05-01 戴帽 ST，且 end_date 缺失；2024-05-01 摘帽更名正常股票
            {"ts_code": "000001.SZ", "name": "*ST平安", "start_date": "2023-05-01", "end_date": None},
            {"ts_code": "000001.SZ", "name": "平安银行", "start_date": "2024-05-01", "end_date": None},
        ])
        monkeypatch.setattr(roles, "read_dataset", lambda *a, **kw: nc.copy())

        out = roles.st_flags(["2023-06-01", "2024-05-01", "2024-06-01"], ["000001.SZ"])
        flagged_days = set(out["trade_date"].tolist())
        assert "2023-06-01" in flagged_days
        assert "2024-05-01" not in flagged_days
        assert "2024-06-01" not in flagged_days

    def test_tushare_client_circuit_breaker_opens_on_repeated_failures(self):
        from app.providers.base import CircuitBreaker, CircuitOpenError, NetworkError
        from app.providers.tushare_client import TushareClient

        class BoomSession:
            trust_env = False
            headers: dict = {}

            def post(self, *a, **kw):
                import requests

                raise requests.ConnectionError("boom")

        breaker = CircuitBreaker(name="test_ts", failure_threshold=2, base_backoff=60.0)
        client = TushareClient(
            token="t" * 40,
            session=BoomSession(),
            sleep_fn=lambda _: None,
            circuit_breaker=breaker,
        )
        with pytest.raises(NetworkError):
            client._post("daily", {}, "")
        with pytest.raises(NetworkError):
            client._post("daily", {}, "")
        with pytest.raises(CircuitOpenError):
            client._post("daily", {}, "")
        assert client.request_count == 2
        assert client.failure_count == 2
