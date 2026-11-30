"""P8.5 状态区影子账本：幂等冻结、20/60 日回填、防篡改与统计口径。

回填验证用**历史锚点**（2024-05-06）而不是等真账本攒够 20 天：
真账本只从 2026-11-25 起，短期内不可能有 20 个交易日，
不注入历史样本就等于「这段逻辑永远没被验证过」。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db.lake import read_dataset
from app.p8 import zone_shadow as zs


def _fake_log(day: str, boards: list[str], *, etf: dict[str, str] | None = None) -> pd.DataFrame:
    etf = etf or {}
    rows = []
    for b in boards:
        rows.append({
            "trade_date": day, "board_id": b, "board_name": b, "caliber": "csi_exact", "level": "L1",
            "style": "cyclical", "zone_label": zs.ZONE_ORDER[1] if b.endswith("A") else zs.ZONE_ORDER[2],
            "opportunity_readiness": 80.0, "risk_level": 0.0,
            "cond_val_low": True, "cond_crowd_low": True, "cond_trend_turn": True,
            "cond_breadth_up": True, "cond_flow_ok": True,
            "flag_crowd_high": False, "flag_accel_high": False,
            "flag_breadth_div": False, "flag_leader_drop": False,
            "board_close": 1000.0, "etf_code": etf.get(b), "etf_adj_close": 1.0,
            **{c: np.nan for c in zs.FWD_COLUMNS},
        })
    return pd.DataFrame(rows)


class TestFreezeGuard:
    def test_refuses_before_shadow_start(self):
        """2026-11-25 之前属于 BURNED_OOS，不许混进干净样本。"""
        res = zs.freeze("2026-11-24", persist=False)
        assert res["status"] == "before_shadow_start"
        assert res["appended"] == 0

    def test_idempotent_when_already_frozen(self, monkeypatch):
        snap = _fake_log("2026-11-25", ["csi:000001.SH"])
        monkeypatch.setattr(zs, "load_snapshot", lambda day=None: snap)
        monkeypatch.setattr(zs, "load_log", lambda: _fake_log("2026-11-25", ["csi:000001.SH"]))
        res = zs.freeze("2026-11-25", persist=False)
        assert res["status"] == "already_frozen"
        assert res["appended"] == 0

    def test_freezes_with_fwd_columns_empty(self, monkeypatch):
        snap = _fake_log("2026-11-25", ["csi:000001.SH", "csi:000002.SH"])
        monkeypatch.setattr(zs, "load_snapshot", lambda day=None: snap)
        monkeypatch.setattr(zs, "load_log", lambda: snap.iloc[0:0])
        res = zs.freeze("2026-11-25", persist=False)
        assert res["status"] == "frozen"
        assert res["appended"] == 2


class TestBackfill:
    DAY = "2024-05-06"

    def test_board_fwd_matches_close_ratio(self):
        log = _fake_log(self.DAY, ["csi:000820.CSI", "csi:000928.SH"])
        out, filled = zs.backfill_frame(log)
        assert filled > 0
        trend = read_dataset("board_trend", "research", date_col="trade_date")
        for r in out.itertuples(index=False):
            s = trend[trend["board_id"] == r.board_id].sort_values("trade_date").reset_index(drop=True)
            i = int(s.index[s["trade_date"] == r.trade_date][0])
            e20 = float(s.close[i + 20]) / float(s.close[i]) - 1.0
            e60 = float(s.close[i + 60]) / float(s.close[i]) - 1.0
            assert abs(float(r.board_fwd_20d) - e20) < 1e-9
            assert abs(float(r.board_fwd_60d) - e60) < 1e-9

    def test_etf_fwd_uses_adjusted_price(self):
        # 必须选一只「窗口内真的分红」的 ETF：515100 在 2023-12-21 复权因子由 1.0 跳到 1.3427，
        # 用没分红的窗口做这个断言等于白测——复权与未复权会碰巧相等
        day, code = "2023-11-23", "515100.SH"
        log = _fake_log(day, ["csi:000820.CSI"], etf={"csi:000820.CSI": code})
        out, _ = zs.backfill_frame(log)
        got = float(out["etf_fwd_20d"].iloc[0])

        px = read_dataset("etf_daily", "normalized", date_col="trade_date")
        adj = read_dataset("etf_adj_factor", "normalized", date_col="trade_date")
        s = px[px["ts_code"] == code][["trade_date", "close"]].copy()
        a = adj[adj["ts_code"] == code][["trade_date", "adj_factor"]]
        s = s.merge(a, on="trade_date", how="left").sort_values("trade_date").reset_index(drop=True)
        s["px"] = pd.to_numeric(s["close"], errors="coerce") * pd.to_numeric(s["adj_factor"], errors="coerce").fillna(1.0)
        s["px_raw"] = pd.to_numeric(s["close"], errors="coerce")
        i = int(s.index[s["trade_date"] == day][0])
        assert abs(float(s.adj_factor.iloc[i + 20]) - float(s.adj_factor.iloc[i])) > 1e-6, "样本窗口内没有除权事件"
        e_adj = float(s.px[i + 20]) / float(s.px[i]) - 1.0
        e_raw = float(s.px_raw[i + 20]) / float(s.px_raw[i]) - 1.0
        assert abs(got - e_adj) < 1e-9
        assert abs(got - e_raw) > 1e-6, "ETF 回填未走复权口径"

    def test_frozen_columns_untouched(self):
        log = _fake_log(self.DAY, ["csi:000820.CSI", "csi:000932.SH"])
        before = zs.frozen_fingerprint(log)
        out, _ = zs.backfill_frame(log)
        assert zs.frozen_fingerprint(out) == before

    def test_only_fwd_columns_change(self):
        log = _fake_log(self.DAY, ["csi:000820.CSI"])
        out, _ = zs.backfill_frame(log)
        changed = [c for c in log.columns if not log[c].equals(out[c])]
        assert set(changed) <= set(zs.FWD_COLUMNS), f"非 fwd 列被改动：{changed}"

    def test_second_run_is_noop(self):
        log = _fake_log(self.DAY, ["csi:000820.CSI"])
        out1, filled1 = zs.backfill_frame(log)
        out2, filled2 = zs.backfill_frame(out1)
        assert filled1 > 0
        assert filled2 == 0, "已回填的格子被重复写入"

    def test_too_recent_is_skipped(self):
        """未来不足 20 个交易日的记录不得回填。"""
        log = _fake_log("2026-11-24", ["csi:000820.CSI"])
        out, filled = zs.backfill_frame(log)
        assert filled == 0
        assert out["board_fwd_20d"].isna().all()

    def test_short_series_leaves_nan(self):
        """停更板块（林业Ⅱ 于 2021-12-10 停更）取不到未来价，必须留空而不是编一个数。"""
        log = _fake_log("2021-12-06", ["sw:801011.SI"])
        out, _ = zs.backfill_frame(log)
        assert pd.isna(out["board_fwd_20d"].iloc[0])


class TestStats:
    def _synthetic(self, n_per_zone: int, ret20: list[float]) -> pd.DataFrame:
        rows = []
        for zone in (zs.ZONE_ORDER[1], zs.ZONE_ORDER[3]):
            for i in range(n_per_zone):
                rows.append({
                    "trade_date": "2026-11-25", "board_id": f"{zone}-{i}",
                    "zone_label": zone, "board_fwd_20d": ret20[i % len(ret20)],
                    "board_fwd_60d": ret20[i % len(ret20)],
                })
        return pd.DataFrame(rows)

    def test_empty_structure_has_all_zones(self):
        st = zs.stats()
        assert st["status"] in ("accumulating", "ok")
        assert len(st["zones"]) == len(zs.ZONE_ORDER)
        for z in st["zones"]:
            assert z["win_rate_20d"] is None or z["status"] == "ok"

    def test_win_rate_and_odds(self, monkeypatch):
        # 每个区各 10 个样本：+10% ×5、-5% ×5 → 胜率 50%，赔率 2.0
        log = self._synthetic(10, [0.10] * 5 + [-0.05] * 5)
        monkeypatch.setattr(zs, "load_log", lambda: log)
        st = zs.stats()
        z = [x for x in st["zones"] if x["zone_label"] == zs.ZONE_ORDER[1]][0]
        assert z["n"] == 10
        assert z["win_rate_20d"] == pytest.approx(0.5)
        assert z["avg_ret_20d"] == pytest.approx(0.025, abs=1e-6)
        assert z["odds_20d"] == pytest.approx(2.0, abs=1e-6)
        # 10 < 20 → 仍在积累，不给胜率结论
        assert z["status"] == "accumulating"
        assert st["status"] == "accumulating"

    def test_enough_samples_marked_ok(self, monkeypatch):
        """每区都够 20 才算可发布——总数够但某区不足，仍判 accumulating。"""
        log = self._synthetic(20, [0.05, -0.02])
        monkeypatch.setattr(zs, "load_log", lambda: log)
        st = zs.stats()
        assert st["samples"] == 40
        assert st["status"] == "ok"
        assert all(x["status"] == "ok" for x in st["zones"] if x["n"] > 0)

    def test_excludes_burned_oos_dates(self, monkeypatch):
        """2026-11-25 之前的样本一律不计入——那是被烧毁的区间。"""
        log = self._synthetic(10, [0.05])
        old = log.copy()
        old["trade_date"] = "2024-08-01"
        monkeypatch.setattr(zs, "load_log", lambda: pd.concat([log, old], ignore_index=True))
        st = zs.stats()
        assert st["samples"] == len(log)


class TestRealLogGuards:
    def test_real_log_only_has_clean_window(self):
        real = zs.load_log()
        if real.empty:
            pytest.skip("影子账本尚未冻结（数据未覆盖 2026-11-25）")
        assert real["trade_date"].min() >= zs.SHADOW_START
        assert set(real["segment"].unique()) == {zs.SEGMENT}
