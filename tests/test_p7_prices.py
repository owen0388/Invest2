"""P7 价格口径：复权等价性、ETF 复权、三套价格分工声明。"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from app.db.lake import layer_dir, read_dataset
from app.research.price_audit import PRICE_SETS, dividend_events

START, END = "2021-01-01", "2021-12-31"


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _merged(codes: list[str]) -> pd.DataFrame:
    px = read_dataset("stock_daily", "normalized", start=START, end=END, date_col="trade_date")
    adj = read_dataset("stock_adj_factor", "normalized", start=START, end=END, date_col="trade_date")
    if px.empty or adj.empty:
        pytest.skip("行情或复权因子不可用")
    px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close", "pct_chg"]].copy()
    adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
    px["close"] = _num(px["close"])
    px["pct_chg"] = _num(px["pct_chg"])
    adj["adj_factor"] = _num(adj["adj_factor"])
    m = px.merge(adj, on=["ts_code", "trade_date"], how="left").sort_values(["ts_code", "trade_date"])
    m["adj_factor"] = m.groupby("ts_code", observed=True)["adj_factor"].ffill()
    m["close_adj"] = m["close"] * m["adj_factor"]
    return m.reset_index(drop=True)


class TestPriceSetsDeclaration:
    def test_sets_declared(self):
        # P8 起把「角色特征（未复权）」与「前端展示价 v_close_fwd」单列，共 6 行口径
        assert len(PRICE_SETS) == 6
        names = {p["price_set"] for p in PRICE_SETS}
        assert "涨跌停与停牌判定" in names
        assert "板指与基准" in names
        assert "角色特征（ret20 / dd20）" in names
        assert any("v_close_fwd" in p["caliber"] for p in PRICE_SETS)

    def test_limit_judgement_uses_raw_price(self):
        """涨跌停判定那一行必须声明「未复权」，这是最容易被改错的一条。"""
        row = [p for p in PRICE_SETS if p["price_set"] == "涨跌停与停牌判定"][0]
        assert "未复权" in row["source"]
        assert "未复权" in row["caliber"]

    def test_board_and_bench_are_price_index(self):
        row = [p for p in PRICE_SETS if p["price_set"] == "板指与基准"][0]
        assert "不含分红" in row["caliber"]


class TestStockAdjustment:
    def test_close_times_factor_equals_bwd(self):
        codes = ["600519.SH", "000001.SZ", "600000.SH"]
        m = _merged(codes)
        bwd = read_dataset("stock_daily_bwd", "normalized", start=START, end=END, date_col="trade_date")
        if bwd.empty:
            pytest.skip("后复权表不可用")
        bwd = bwd[bwd["ts_code"].isin(codes)][["ts_code", "trade_date", "close_bwd"]].copy()
        bwd["close_bwd"] = _num(bwd["close_bwd"])
        cmp = m[["ts_code", "trade_date", "close_adj"]].merge(bwd, on=["ts_code", "trade_date"], how="inner")
        if cmp.empty:
            pytest.skip("无可比行")
        assert (cmp["close_adj"] - cmp["close_bwd"]).abs().max() < 1e-9

    def test_adjusted_return_matches_pct_chg_chain(self):
        codes = ["600519.SH", "000001.SZ", "600000.SH"]
        m = _merged(codes)
        g = m.groupby("ts_code", observed=True)
        m["ret20_adj"] = g["close_adj"].pct_change(20)
        m["log_f"] = np.log((1.0 + m["pct_chg"] / 100.0).where(lambda x: x > 0))
        m["ret20_pct"] = np.exp(
            m.groupby("ts_code", observed=True)["log_f"].transform(
                lambda s: s.rolling(20, min_periods=20).sum()
            )
        ) - 1.0
        d = (m["ret20_adj"] - m["ret20_pct"]).abs().max()
        assert d < 1e-4, f"复权收益与 pct_chg 链乘不一致：{d}"


class TestDividendEvents:
    def test_events_only_on_factor_jump(self):
        adj = read_dataset("stock_adj_factor", "normalized", start=START, end=END, date_col="trade_date")
        if adj.empty:
            pytest.skip("复权因子不可用")
        adj = adj[adj["ts_code"] == "600519.SH"][["ts_code", "trade_date", "adj_factor"]].copy()
        adj["adj_factor"] = _num(adj["adj_factor"])
        ev = dividend_events(adj.sort_values("trade_date"))
        if ev.empty:
            pytest.skip("该股区间内无除权")
        assert (ev["ratio"] > 0).all()
        # 每只票的事件数不可能超过其行数-1
        assert len(ev) <= len(adj) - 1


class TestEtfAdjustment:
    def test_resolver_uses_adjusted_series(self):
        from app.research.etf_map import EtfResolver

        code, start, end = "510880.SH", "2020-12-18", "2021-01-18"
        daily = read_dataset("etf_daily", "normalized", start="2020-12-01", end="2021-02-01", date_col="trade_date")
        adj = read_dataset("etf_adj_factor", "normalized", start="2020-12-01", end="2021-02-01", date_col="trade_date")
        if daily.empty or adj.empty:
            pytest.skip("ETF 数据不可用")
        t = daily[daily["ts_code"] == code][["trade_date", "close"]].merge(
            adj[adj["ts_code"] == code][["trade_date", "adj_factor"]], on="trade_date", how="left"
        ).sort_values("trade_date")
        t["close"] = _num(t["close"])
        t["adj_factor"] = _num(t["adj_factor"]).ffill().fillna(1.0)
        t["close_adj"] = t["close"] * t["adj_factor"]
        t = t.set_index("trade_date")
        if start not in t.index or end not in t.index:
            pytest.skip("样本窗不在数据内")
        expect = float(t.at[end, "close_adj"] / t.at[start, "close_adj"] - 1.0)

        resolver = EtfResolver().load()
        got = resolver.return_between(code, start, end)
        assert got is not None
        assert abs(float(got) - expect) < 1e-9, "ETF 收益没有走复权序列"


class TestAuditArtifact:
    def _payload(self) -> dict:
        path = layer_dir("findings") / "p7_price_audit.json"
        if not path.exists():
            pytest.skip("价格审计结果未生成，请先运行 refresh_p7")
        return json.loads(path.read_text(encoding="utf-8"))

    def test_structure(self):
        p = self._payload()
        assert p["status"] == "ok"
        for key in ("stock", "etf", "dividend_gap"):
            assert p.get(key), f"缺 {key}"
        assert len(p["price_sets"]) == 6

    def test_stock_universe_diff_is_float_noise(self):
        p = self._payload()
        u = p["stock"]["universe"]
        assert u["observations"] > 100_000
        assert u["max_abs_diff"] < 1e-3, "复权收益与链乘的差超出浮点误差量级"

    def test_etf_no_missing_factor(self):
        p = self._payload()
        rc = p["etf"]["resolver_check"]
        assert rc.get("checked", 0) >= 3
        assert rc.get("max_abs_diff", 1.0) < 1e-12

    def test_dividend_gap_is_positive(self):
        """价格指数不含分红，全收益序列应当更高。"""
        p = self._payload()
        gap = p["dividend_gap"]
        assert gap["status"] == "ok"
        assert gap["annual_gap"] > 0
