"""P9：实盘口径止血的回归测试。

覆盖三件事：

1. 融资余额按 T-1 披露口径回退（``dimensions._lag_margin``）；
2. ``backtest.simulate`` 的 ``exec_price="next_open"`` 用 T+1 开盘价成交；
3. 口径页的载体证据块与成本表述不再回退到旧数字。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


# ------------------------------------------------------------- 融资披露时点
class TestMarginDisclosureLag:
    def _frame(self) -> pd.DataFrame:
        dates = ["2022-01-03", "2022-01-04", "2022-01-05"]
        rows = []
        for b, base in (("A", 0.10), ("B", 0.50)):
            for i, d in enumerate(dates):
                rows.append(
                    {"trade_date": d, "board_id": b, "margin_ratio": base + i * 0.01,
                     "margin_coverage": 0.9}
                )
        return pd.DataFrame(rows)

    def test_shift_by_one_trading_day(self):
        from app.research.dimensions import _lag_margin

        out = _lag_margin(self._frame())
        a = out[out["board_id"] == "A"].sort_values("trade_date")
        assert np.isnan(a["margin_ratio"].iloc[0]), "首日没有前一交易日，应为空而不是 0"
        assert a["margin_ratio"].iloc[1] == pytest.approx(0.10)
        assert a["margin_ratio"].iloc[2] == pytest.approx(0.11)

    def test_no_cross_board_leak(self):
        from app.research.dimensions import _lag_margin

        out = _lag_margin(self._frame())
        b = out[out["board_id"] == "B"].sort_values("trade_date")
        # B 的首日不能拿到 A 的尾部值
        assert np.isnan(b["margin_ratio"].iloc[0])
        assert b["margin_ratio"].iloc[1] == pytest.approx(0.50)

    def test_coverage_shifted_together(self):
        from app.research.dimensions import _lag_margin

        df = self._frame()
        df.loc[df["trade_date"] == "2022-01-04", "margin_coverage"] = 0.0
        out = _lag_margin(df)
        a = out[out["board_id"] == "A"].sort_values("trade_date")
        # 01-04 的覆盖率 0.0 应出现在 01-05
        assert a["margin_coverage"].iloc[2] == pytest.approx(0.0)

    def test_gap_carries_last_known_value(self):
        """两融明细中间断档时，不能把 NaN 挪到后面几天，应取最后一个已知值。"""
        from app.research.dimensions import _lag_margin

        df = pd.DataFrame(
            {
                "trade_date": ["2022-01-03", "2022-01-04", "2022-01-05"],
                "board_id": ["A", "A", "A"],
                "margin_ratio": [0.10, np.nan, 0.12],
                "margin_coverage": [0.9, np.nan, 0.9],
            }
        )
        out = _lag_margin(df).sort_values("trade_date")
        assert np.isnan(out["margin_ratio"].iloc[0])
        # 01-04 没有新数据，T=01-05 能看到的仍是 01-03 的值
        assert out["margin_ratio"].iloc[1] == pytest.approx(0.10)
        assert out["margin_ratio"].iloc[2] == pytest.approx(0.10)

    def test_lag_zero_is_noop(self):
        from app.research.dimensions import _lag_margin

        df = self._frame()
        out = _lag_margin(df, lag=0)
        assert out.equals(df)


# ------------------------------------------------------------- 执行价格对照
class TestNextOpenExecution:
    """``exec_price="next_open"``：T 日收盘信号，T+1 开盘价成交。"""

    DATES = [f"2020-03-{d:02d}" for d in (2, 3, 4, 5, 6, 9, 10, 11, 12, 13)]
    RB = ["2020-03-02", "2020-03-04", "2020-03-06", "2020-03-09"]

    def _ctx(self):
        from app.research.backtest import BtContext

        close = {d: 100.0 + i for i, d in enumerate(self.DATES)}
        # 开盘价刻意与收盘价不同，用来区分「按收盘成交」和「按次日开盘成交」
        open_px = {d: 200.0 + i * 2 for i, d in enumerate(self.DATES)}

        ctx = BtContext()
        ctx.dates = list(self.DATES)
        ctx.board_close = pd.DataFrame({"X": close})
        ctx.board_open = pd.DataFrame({"X": open_px})
        ctx.bench = {
            "000300": pd.Series({d: 100.0 + i for i, d in enumerate(self.DATES)}),
            "000985": pd.Series({d: 100.0 + i for i, d in enumerate(self.DATES)}),
        }
        ctx.rebalance = {"W": list(self.RB)}
        ctx.tracks = {"A": ["X"]}
        ctx.comp = pd.DataFrame({"board_id": ["X"]})
        ctx.comp_boards = {"X"}
        ctx.scores = lambda track, day, column="composite_pct": {"X": 1.0}
        ctx.track_caliber = lambda track: "csi_exact"
        return ctx, close, open_px

    def test_exec_date_is_next_trading_day(self):
        from app.research.backtest import simulate

        ctx, _, _ = self._ctx()
        out = simulate(ctx, "A", "W", segment="full", cost=0.0, exec_price="next_open")
        assert out["periods"], "开盘轨应产出记录"
        first = out["periods"][0]
        assert first["exec_price"] == "next_open"
        assert first["rebalance_date"] == self.RB[0]
        assert first["exec_date"] == self.DATES[1], "T 日信号应在 T+1 开盘成交"

    def test_return_is_open_to_open(self):
        from app.research.backtest import simulate

        ctx, close, open_px = self._ctx()
        out = simulate(ctx, "A", "W", segment="full", cost=0.0, exec_price="next_open")
        rec = out["periods"][0]
        # 首期 03-02 信号 → 03-03 开盘买入 → 03-04 信号 → 03-05 开盘换仓
        expected = open_px[self.DATES[3]] / open_px[self.DATES[1]] - 1.0
        # 落盘记录保留 6 位小数，比较用 1e-6 容差
        assert rec["net_return"] == pytest.approx(expected, abs=1e-6), \
            "持有期应按开盘—开盘结算，而不是收盘—收盘"

    def test_close_mode_unchanged(self):
        from app.research.backtest import simulate

        ctx, close, open_px = self._ctx()
        out = simulate(ctx, "A", "W", segment="full", cost=0.0)
        rec = out["periods"][0]
        expected = close[self.RB[1]] / close[self.RB[0]] - 1.0
        assert rec["exec_price"] == "close"
        assert rec["exec_date"] == rec["rebalance_date"]
        assert rec["net_return"] == pytest.approx(expected, abs=1e-9)

    def test_close_mode_does_not_load_open_prices(self):
        from app.research.backtest import simulate

        ctx, _, _ = self._ctx()
        ctx.board_open = None
        out = simulate(ctx, "A", "W", segment="full", cost=0.0)
        assert out["periods"]
        assert ctx.board_open is None, "收盘轨不应触发开盘价读取"

    def test_next_open_rejects_etf_track(self):
        from app.research.backtest import simulate

        ctx, _, _ = self._ctx()
        with pytest.raises(ValueError):
            simulate(ctx, "A", "W", segment="full", executable=True, exec_price="next_open")

    def test_unknown_exec_price_rejected(self):
        from app.research.backtest import simulate

        ctx, _, _ = self._ctx()
        with pytest.raises(ValueError):
            simulate(ctx, "A", "W", segment="full", exec_price="vwap")


# ------------------------------------------------------------- 口径页证据块
class TestMethodologyEvidence:
    def _seed(self):
        from app.db.lake import upsert_year_partition

        rows = [
            {"segment": "IS", "vehicle": "板块指数", "vehicle_key": "board", "role": None, "top_n": 0,
             "gross_excess_ann": 0.0945, "cost_drag_ann": -0.0339, "excess_ann": 0.0606,
             "cash_slot_share": 0.0},
            {"segment": "IS", "vehicle": "映射ETF", "vehicle_key": "etf", "role": None, "top_n": 0,
             "gross_excess_ann": 0.0581, "cost_drag_ann": -0.0318, "excess_ann": 0.0263,
             "cash_slot_share": 0.153509},
            {"segment": "IS", "vehicle": "个股-core", "vehicle_key": "stock_core", "role": "core", "top_n": 3,
             "gross_excess_ann": 0.1232, "cost_drag_ann": -0.0532, "excess_ann": 0.0700,
             "cash_slot_share": np.nan},
        ]
        df = pd.DataFrame(rows)
        df["year"] = 2026
        upsert_year_partition(
            df, "findings", "p7_vehicle_compare",
            pk=("segment", "vehicle_key", "top_n"), source="test",
        )

    def test_vehicle_evidence_reads_table(self, p1_env):
        from app.p8.discipline import methodology_payload

        self._seed()
        payload = methodology_payload()
        ev = payload["vehicle_evidence"]
        assert ev["status"] == "ok"
        assert ev["etf_gap_annual"] == pytest.approx(0.0343, abs=1e-4)
        assert ev["etf_cash_slot_pct"] == pytest.approx(15.35, abs=0.01)
        assert [r["label"] for r in ev["rows"]] == ["板块指数", "映射 ETF", "个股 core N=3"]
        # 净超额与相对板指的差
        assert ev["rows"][2]["gap_vs_board_pp"] == pytest.approx(0.94, abs=0.01)

    def test_old_etf_cost_wording_removed(self, p1_env):
        from app.p8.discipline import methodology_payload

        text = methodology_payload()["cost_assumptions"]
        assert "3.43pp" in text, "必须给出修复后的真实缺口"
        assert "15.35%" in text, "必须写明无 ETF 可执行的现金空位占比"
        # 旧数字可以留作对照，但必须明确标注作废，不能被当成现行口径引用
        assert "1.1pp" not in text or "作废" in text

    def test_missing_table_degrades(self, p1_env):
        from app.p8.discipline import methodology_payload

        # 不写任何文件：表缺失时应降级而不是抛错
        ev = methodology_payload()["vehicle_evidence"]
        assert ev["status"] in ("unavailable", "empty")
