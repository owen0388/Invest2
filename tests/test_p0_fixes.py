"""P0 缺陷修复的回归测试。

覆盖 ``docs/AUDIT_P0_REVIEW_20261130.md`` 里被判定成立的条目，确保修复不会被回退：

* P0-1.1 停牌期估值连续（复牌跳空不被抹掉）
* P0-1.2 卖出顺延到「首个可卖交易日」而不是下一个调仓日
* P0-1.3 现金不透支（不出现无息负现金杠杆）
* P0-2.1 滑点阈值按「元」计，amount 千元必须先换算
* P0-3.2 财报陈旧度上限
* P0-4.2 复权因子断档 ffill，不得回退成 1.0
* P0-5.2 分区替换原子化 + 清理陈旧年份
* P0-5.3 ETF 排序白名单列名与快照列一致
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.adj_utils import attach_adj_factor
from app.research.p7_engine import compile_panel, simulate_stock_portfolio, slippage


# --------------------------------------------------------------------- 复权
class TestAdjFactorFfill:
    def test_gap_is_carried_forward(self):
        """累计因子 3.2 的标的，中间某日缺因子时不能掉回 1.0。"""
        daily = pd.DataFrame({
            "ts_code": ["A"] * 4,
            "trade_date": ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"],
            "close": [10.0, 10.2, 10.1, 10.3],
        })
        adj = pd.DataFrame({
            "ts_code": ["A", "A", "A"],
            "trade_date": ["2020-01-02", "2020-01-03", "2020-01-07"],
            "adj_factor": [3.2, 3.2, 3.2],
        })
        out = attach_adj_factor(daily, adj).set_index("trade_date")
        assert (out["adj_factor"] == 3.2).all(), "缺因子日必须前向填充，不能回退 1.0"
        assert not out["_adj_fallback"].any()

    def test_only_all_missing_falls_back_to_one(self):
        daily = pd.DataFrame({
            "ts_code": ["A", "B"], "trade_date": ["2020-01-02", "2020-01-02"], "close": [10.0, 20.0],
        })
        adj = pd.DataFrame({"ts_code": ["B"], "trade_date": ["2020-01-02"], "adj_factor": [2.0]})
        out = attach_adj_factor(daily, adj).set_index("ts_code")
        assert out.loc["A", "adj_factor"] == 1.0
        assert bool(out.loc["A", "_adj_fallback"]) is True
        assert out.loc["B", "adj_factor"] == 2.0
        assert bool(out.loc["B", "_adj_fallback"]) is False

    def test_leading_gap_uses_first_known_factor(self):
        daily = pd.DataFrame({
            "ts_code": ["A", "A"], "trade_date": ["2020-01-02", "2020-01-03"], "close": [1.0, 1.0],
        })
        adj = pd.DataFrame({"ts_code": ["A"], "trade_date": ["2020-01-03"], "adj_factor": [1.8]})
        out = attach_adj_factor(daily, adj).set_index("trade_date")
        assert out.loc["2020-01-02", "adj_factor"] == 1.8, "区间起点早于首个因子日时应向后取"


# --------------------------------------------------------------------- 滑点
class TestSlippageUnit:
    def test_amount_in_thousand_yuan_maps_to_correct_tier(self):
        """日成交 10 亿元 = 1e6 千元，换算成元后应命中第一档 0.05%。"""
        rows = [
            {"ts_code": "A", "trade_date": f"2022-01-{d:02d}",
             "close": 10.0, "close_adj": 10.0, "up_limit": 11.0, "down_limit": 9.0,
             "amount": 1e6, "suspended": False}
            for d in range(3, 25)
        ]
        panel = {}
        for r in rows:
            panel.setdefault(r["ts_code"], []).append(r)
        frames = {}
        for code, rs in panel.items():
            df = pd.DataFrame(rs).set_index("trade_date").sort_index()
            df["suspended"] = df.get("suspended", False)
            frames[code] = df
        compiled = compile_panel(frames)
        amt20 = compiled["A"]["2022-01-24"]["amt20"]
        assert amt20 == pytest.approx(1e9), "编译期必须把千元换算成元"
        assert slippage(amt20) == 0.0005


# --------------------------------------------------------------------- 引擎
def _compiled(rows: list[dict]) -> dict[str, dict[str, dict]]:
    frames: dict[str, list[dict]] = {}
    for r in rows:
        frames.setdefault(r["ts_code"], []).append(r)
    panel = {}
    for code, rs in frames.items():
        df = pd.DataFrame(rs).set_index("trade_date").sort_index()
        df["suspended"] = df.get("suspended", False)
        panel[code] = df
    return compile_panel(panel)


def _row(code: str, day: str, px: float, *, up: float | None = None, down: float | None = None,
         sus: bool = False, no_quote: bool = False) -> dict:
    return {"ts_code": code, "trade_date": day, "close": px, "close_adj": px,
            "up_limit": up if up is not None else px * 1.1,
            "down_limit": down if down is not None else px * 0.9,
            "amount": 1e6, "suspended": sus, "has_quote": not no_quote}


class _Ctx:
    """simulate_stock_portfolio 只需要 dates 与 bench。"""

    def __init__(self, dates: list[str]) -> None:
        self.dates = dates
        self.bench = {"000300": {d: 4000.0 for d in dates}}


def _run(compiled, dates, steps, *, top_n=1):
    selections = pd.DataFrame({"rebalance_date": [s["t"] for s in steps],
                               "next_date": [s["t_next"] for s in steps],
                               "board_list": [["b"] for _ in steps]})
    roles = pd.DataFrame({"trade_date": dates[:1], "board_id": ["b"], "ts_code": ["A"],
                          "is_leader": [True], "is_excluded": [False], "ret20": [1.0]})
    return simulate_stock_portfolio(
        _Ctx(dates), selections, roles, role="leader", top_n=top_n, segment="IS",
        compiled=compiled, pool=roles[["ts_code"]], plan=steps,
    )


class TestExecutionEngine:
    def test_suspension_gap_is_counted_once_not_dropped(self):
        """停牌两天后复牌 -30%：这一段必须计入 gross，而不是被记成 0。"""
        dates = ["2022-01-03", "2022-01-04", "2022-01-05", "2022-01-06", "2022-01-07", "2022-01-10"]
        compiled = _compiled([
            _row("A", "2022-01-03", 10.0),
            _row("A", "2022-01-04", 10.0, sus=True),
            _row("A", "2022-01-05", 10.0, sus=True),
            _row("A", "2022-01-06", 7.0, down=7.0),   # 复牌跳空 -30%
            _row("A", "2022-01-07", 7.0, down=6.3),
            _row("A", "2022-01-10", 7.0, down=6.3),
        ])
        steps = [{"t": "2022-01-03", "t_next": "2022-01-06", "boards": ["b"],
                  "candidates": np.array(["A"]), "target": ["A"], "fallback": []}]
        out = _run(compiled, dates, steps)
        gross = out["gross"][0]
        assert gross < -0.25, f"复牌跳空必须计入收益，实际 gross={gross}"

    def test_sell_deferred_to_first_tradable_day(self):
        """跌停当天卖不掉，次日（非调仓日）必须卖掉，而不是拖到下一个调仓日。"""
        dates = ["2022-01-03", "2022-01-04", "2022-01-05", "2022-01-06", "2022-01-07", "2022-01-10"]
        compiled = _compiled([
            _row("A", "2022-01-03", 10.0),
            _row("A", "2022-01-04", 9.0, down=9.0),   # 跌停封死
            _row("A", "2022-01-05", 9.2),
            _row("A", "2022-01-06", 9.3),
            _row("A", "2022-01-07", 9.3),
            _row("A", "2022-01-10", 9.3),
            *[_row("B", d, 20.0) for d in dates],
        ])
        steps = [
            {"t": "2022-01-03", "t_next": "2022-01-04", "boards": ["b"],
             "candidates": np.array(["A"]), "target": ["A"], "fallback": []},
            {"t": "2022-01-04", "t_next": "2022-01-10", "boards": ["b"],
             "candidates": np.array(["B"]), "target": ["B"], "fallback": []},
        ]
        out = _run(compiled, dates, steps, top_n=2)
        assert out["metrics"]["blocked_sell_events"] >= 1, "跌停当天应记录一次被挡"
        # 跌停当日 A 卖不掉；次日（01-05，非调仓日）必须卖掉，而不是拖到 01-10
        last = out["periods"][-1]
        assert last["holdings"] == "B", f"顺延卖出未生效，实际持仓={last['holdings']}"

    def test_cash_never_goes_negative(self):
        """保留仓位暴涨后，买入预算必须受现金约束，不允许出现负现金。"""
        dates = ["2022-01-03", "2022-01-04", "2022-01-05", "2022-01-06", "2022-01-07", "2022-01-10"]
        rows = [_row("A", d, px) for d, px in zip(dates, [10.0, 40.0, 40.0, 40.0, 40.0, 40.0])]
        for d in dates:
            rows += [_row("B", d, 10.0), _row("C", d, 10.0)]
        compiled = _compiled(rows)
        steps = [
            {"t": "2022-01-03", "t_next": "2022-01-04", "boards": ["b"],
             "candidates": np.array(["A", "B"]), "target": ["A", "B"], "fallback": []},
            # A 翻四倍后继续持有，只腾出 B 的现金去买 C：
            # 旧实现按 total/top_n（=1.25）扣款，现金只有 0.5 -> 变负
            {"t": "2022-01-04", "t_next": "2022-01-10", "boards": ["b"],
             "candidates": np.array(["A", "C"]), "target": ["A", "C"], "fallback": []},
        ]
        out = _run(compiled, dates, steps, top_n=2)
        assert out["periods"][0]["net_return"] > 0.5, "构造前提：A 应大幅上涨"
        assert out["periods"][-1]["cash_weight"] >= -1e-9, "现金不得为负（否则就是无息杠杆）"


# --------------------------------------------------------------------- PIT
class TestResolvePitStaleness:
    def test_stale_report_is_dropped(self):
        from app.research.fundamental import resolve_pit

        versions = pd.DataFrame({
            "ts_code": ["A"], "end_date": ["2019-12-31"], "ann": ["2020-03-31"],
            "rev_yoy_calc": [0.2],
        })
        grid = pd.DataFrame({"ts_code": ["A", "A"],
                             "trade_date": ["2020-06-30", "2022-06-30"]})
        out = resolve_pit(versions, grid, value_cols=["rev_yoy_calc"], max_age_days=400)
        fresh = out[out["trade_date"] == "2020-06-30"]["rev_yoy_calc"].iloc[0]
        stale = out[out["trade_date"] == "2022-06-30"]["rev_yoy_calc"].iloc[0]
        assert fresh == pytest.approx(0.2)
        assert pd.isna(stale), "超过 400 天的陈旧财报必须置空"

    def test_without_cap_keeps_backward_compat(self):
        from app.research.fundamental import resolve_pit

        versions = pd.DataFrame({"ts_code": ["A"], "end_date": ["2019-12-31"],
                                 "ann": ["2020-03-31"], "v": [1.0]})
        grid = pd.DataFrame({"ts_code": ["A"], "trade_date": ["2022-06-30"]})
        out = resolve_pit(versions, grid, value_cols=["v"])
        assert out["v"].iloc[0] == pytest.approx(1.0)


# --------------------------------------------------------------------- 分区
class TestPartitionReplace:
    def test_replace_drops_ghost_rows_and_stale_years(self, p1_env):
        from app.db.lake import read_dataset, replace_year_partition

        old = pd.DataFrame({"trade_date": ["2026-12-31"], "board_id": ["x"], "v": [1],
                            "year": [2026]})
        replace_year_partition(old, "research", "tmp_rank", pk=("trade_date", "board_id"),
                               source="test")
        new = pd.DataFrame({"trade_date": ["2027-01-04"], "board_id": ["x"], "v": [2],
                            "year": [2027]})
        replace_year_partition(new, "research", "tmp_rank", pk=("trade_date", "board_id"),
                               source="test", drop_stale_years=True)
        df = read_dataset("tmp_rank", "research", date_col="trade_date")
        assert len(df) == 1, "旧年份分区必须被清理，否则榜单会双份"
        assert str(df["trade_date"].iloc[0]) == "2027-01-04"
        assert int(df["v"].iloc[0]) == 2, "整分区替换不能残留幽灵行"


# --------------------------------------------------------------------- API
class TestApiWhitelist:
    def test_etf_sort_matches_snapshot_columns(self):
        from app.p8.api import ETF_SORT

        assert "strength_pct" in ETF_SORT
        assert "board_strength_pct" not in ETF_SORT, "白名单列名必须与 p8_etf_rank 实际列一致"

# --------------------------------------------------------------------- 对照轨
class TestExecLag:
    """P0-3.5：信号滞后一天（用 T-1 分位、T 日收盘成交）应可独立跑通。"""

    def _ctx(self):
        import pandas as pd

        dates = [f"2020-03-{d:02d}" for d in range(2, 13)]
        rb = dates[::2]
        prices = {"X": [1.0 + 0.01 * i for i in range(len(dates))],
                  "Y": [1.0 + 0.02 * i for i in range(len(dates))]}
        ctx = type("C", (), {})()
        ctx.dates = dates
        ctx.board_close = pd.DataFrame(prices, index=dates)
        dates_s = pd.Series(range(len(dates)), index=dates, dtype=float)
        ctx.bench = {"000300": dates_s, "000985": dates_s}
        ctx.rebalance = {"W": rb}
        ctx.tracks = {"A": ["X", "Y"]}
        ctx.comp_boards = {"X", "Y"}
        ctx.comp = pd.DataFrame({"board_id": ["X", "Y"]})
        # 逐日分值：按交易日索引交替，确保 lag=1 取到的是 T-1 交易日而非上一个调仓日
        m = {}
        for i, d in enumerate(dates):
            m[d] = {"X": 1.0 if i % 2 == 0 else 0.0, "Y": 0.0 if i % 2 == 0 else 1.0}
        ctx.scores = lambda track, day, column="composite_pct": m.get(day, {})
        ctx.track_caliber = lambda track: "csi_exact"
        ctx.resolver = None
        return ctx, rb

    def test_lag_zero_uses_same_day(self):
        from app.research.backtest import simulate

        ctx, rb = self._ctx()
        out = simulate(ctx, "A", "W", segment="full", exec_lag=0)
        assert out["periods"], "对照轨应产出记录"
        assert out["periods"][0]["signal_date"] == rb[0]

    def test_lag_one_uses_previous_day(self):
        from app.research.backtest import simulate

        ctx, rb = self._ctx()
        out = simulate(ctx, "A", "W", segment="full", exec_lag=1)
        assert out["periods"], "滞后轨应产出记录"
        # rb[0] 位于 dates[0]，没有前一个交易日被跳过；rb[1]=dates[2] 应消费 dates[1]（T-1），不是 rb[0]=dates[0]
        assert out["periods"][0]["rebalance_date"] == rb[1]
        expected_prev_day = ctx.dates[ctx.dates.index(rb[1]) - 1]
        assert out["periods"][0]["signal_date"] == expected_prev_day
        assert out["periods"][0]["signal_date"] != rb[0]
        # 与零延迟相比，lag=0 时 signal_date 恒等于 rebalance_date
        lag0 = simulate(ctx, "A", "W", segment="full", exec_lag=0)
        for rec in lag0["periods"]:
            assert rec["signal_date"] == rec["rebalance_date"]


# ------------------------------------------------------------------ 9. 财报环比上一季（更正公告 + 缺期）
class TestFundamentalPrevQuarter:
    def test_restatement_does_not_subtract_self_and_gap_is_nan(self, monkeypatch):
        from app.research import fundamental

        raw = pd.DataFrame([
            # 2023-12-31 两版（初版 8%，更正 9%）
            {"ts_code": "000001.SZ", "end_date": "2023-12-31", "ann_date": "2024-03-20",
             "or_yoy": 8.0, "netprofit_yoy": 5.0, "dt_netprofit_yoy": 5.0,
             "roe_yearly": 10.0, "profit_dedt": 100.0, "debt_to_assets": 40.0},
            {"ts_code": "000001.SZ", "end_date": "2023-12-31", "ann_date": "2024-07-01",
             "or_yoy": 9.0, "netprofit_yoy": 5.0, "dt_netprofit_yoy": 5.0,
             "roe_yearly": 10.0, "profit_dedt": 100.0, "debt_to_assets": 40.0},
            # 2024-03-31 两版（初版 10%，更正 12%）
            {"ts_code": "000001.SZ", "end_date": "2024-03-31", "ann_date": "2024-04-25",
             "or_yoy": 10.0, "netprofit_yoy": 6.0, "dt_netprofit_yoy": 6.0,
             "roe_yearly": 11.0, "profit_dedt": 110.0, "debt_to_assets": 40.0},
            {"ts_code": "000001.SZ", "end_date": "2024-03-31", "ann_date": "2024-08-10",
             "or_yoy": 12.0, "netprofit_yoy": 6.0, "dt_netprofit_yoy": 6.0,
             "roe_yearly": 11.0, "profit_dedt": 110.0, "debt_to_assets": 40.0},
            # 跳空缺 2024-06-30，直接给 2024-09-30：上一季缺失，accel_ind 应为 NaN 而非跨两季相减
            {"ts_code": "000001.SZ", "end_date": "2024-09-30", "ann_date": "2024-10-28",
             "or_yoy": 20.0, "netprofit_yoy": 8.0, "dt_netprofit_yoy": 8.0,
             "roe_yearly": 12.0, "profit_dedt": 120.0, "debt_to_assets": 40.0},
        ])
        monkeypatch.setattr(fundamental, "read_dataset", lambda *a, **kw: raw.copy())

        out = fundamental._load_indicator()
        q1_init = out[(out["end_date"] == "2024-03-31") & (out["ann"] == "2024-04-25")].iloc[0]
        q1_rest = out[(out["end_date"] == "2024-03-31") & (out["ann"] == "2024-08-10")].iloc[0]
        q3_gap = out[out["end_date"] == "2024-09-30"].iloc[0]

        # 初版 2024-04-25 只能看到 2023-12-31 的 8.0 -> accel = 2.0
        assert q1_init["accel_ind"] == pytest.approx(2.0)
        # 更正版 2024-08-10 看到 2023-12-31 的 9.0 -> accel = 3.0（不是 12-10=2 或 0）
        assert q1_rest["accel_ind"] == pytest.approx(3.0)
        # 缺 2024-06-30 时不跨期硬减
        assert pd.isna(q3_gap["accel_ind"])


# ------------------------------------------------------------------ 10. 跨年双分区下 /radar 与 /boards 锚点过滤
class TestApiAnchorFilter:
    def test_radar_and_board_detail_lock_to_latest_trade_date(self, monkeypatch):
        import duckdb
        from app.p8 import api, views

        con = duckdb.connect(":memory:")
        board_df = pd.DataFrame([
            {"trade_date": "2026-12-31", "board_id": "SW_A", "caliber": "sw", "level": "L1",
             "pool_rank": 1, "zone_status": "观望", "cash_slot_share": 0.0, "executable": True},
            {"trade_date": "2027-01-04", "board_id": "SW_A", "caliber": "sw", "level": "L1",
             "pool_rank": 1, "zone_status": "观望", "cash_slot_share": 0.0, "executable": True},
        ])
        stock_df = pd.DataFrame([
            {"trade_date": "2026-12-31", "board_id": "SW_A", "ts_code": "000001.SZ", "name": "旧期",
             "role_tags": "core", "risk_tags": "", "ret20": 0.01, "ret20_pct": 0.5, "dd20": -0.02,
             "pb_pct": 0.3, "ep_pct": 0.6, "circ_mv": 100.0, "amt20": 10.0, "v_close_fwd": 10.0},
            {"trade_date": "2027-01-04", "board_id": "SW_A", "ts_code": "000001.SZ", "name": "新期",
             "role_tags": "core", "risk_tags": "", "ret20": 0.02, "ret20_pct": 0.7, "dd20": -0.01,
             "pb_pct": 0.3, "ep_pct": 0.6, "circ_mv": 100.0, "amt20": 10.0, "v_close_fwd": 10.5},
        ])
        trend_df = pd.DataFrame([
            {"trade_date": "2027-01-04", "board_id": "SW_A", "close": 100.0, "ma20": 98.0,
             "ma60": 95.0, "ret20": 0.02, "ret60": 0.05, "drawdown60": -0.01, "amount_pct20": 0.5},
        ])
        con.register("v_board_rank", board_df)
        con.register("v_stock_rank", stock_df)
        con.register("v_board_trend", trend_df)

        existing = {"v_board_rank", "v_stock_rank", "v_board_trend"}
        monkeypatch.setattr(views, "table_exists", lambda name: name in existing)
        monkeypatch.setattr(views, "query", lambda sql, params=None: con.execute(sql, params or []).df())
        monkeypatch.setattr("app.p8.rules.latest_period", lambda anchor: {})

        radar_res = api.radar()
        assert radar_res["anchor_date"] == "2027-01-04"
        assert radar_res["total_boards"] == 1

        detail_res = api.board_detail("SW_A", days=250)
        assert len(detail_res["roles"]) == 1
        assert detail_res["roles"][0]["name"] == "新期"
        con.close()


# --------------------------------------------------------------------- 日更补数
class TestRefreshNowPartialDay:
    """当日「日期存在但板块没发全」时，refresh_now 必须再抓一次，而不是只重建快照。"""

    def _args(self):
        import argparse

        return argparse.Namespace(dry_run=False, no_log=True, max_days=10, full_findings=False)

    def test_partial_day_triggers_resync(self, monkeypatch, p1_env):
        import importlib.util
        import sys
        from pathlib import Path as _P

        root = _P(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("refresh_now_mod", root / "scripts" / "refresh_now.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["refresh_now_mod"] = mod
        spec.loader.exec_module(mod)

        calls: list[list[str]] = []

        def fake_run(argv):
            calls.append(list(argv))
            return 0, "[fake] ok"

        partial_info = {
            "asof": "2026-11-30", "missing_days": [], "partial_day": "2026-11-30",
            "partial_boards": 11, "rows": [{"stale": True}],
        }
        done_info = dict(partial_info, partial_day=None, partial_boards=None)

        infos = [partial_info, done_info, done_info]

        monkeypatch.setattr(mod.check_fresh, "inspect", lambda *a, **k: infos.pop(0))
        monkeypatch.setattr(mod, "_run", fake_run)

        code = mod._run_refresh(self._args())
        assert code == 0
        assert any(c[0].endswith("schedule_daily.py") and "2026-11-30" in c for c in calls), \
            "板块未发全时必须重新抓这一天"
        assert calls[-1][0].endswith("build_p8_snapshot.py")

    def test_partial_day_still_partial_returns_1(self, monkeypatch, p1_env):
        import importlib.util
        import sys
        from pathlib import Path as _P

        root = _P(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("refresh_now_mod2", root / "scripts" / "refresh_now.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["refresh_now_mod2"] = mod
        spec.loader.exec_module(mod)

        calls: list[list[str]] = []
        monkeypatch.setattr(mod, "_run", lambda argv: (calls.append(list(argv)), (0, ""))[1])
        partial = {"asof": "2026-11-30", "missing_days": [], "partial_day": "2026-11-30",
                   "partial_boards": 11, "rows": [{"stale": True}]}
        monkeypatch.setattr(mod.check_fresh, "inspect", lambda *a, **k: dict(partial))

        assert mod._run_refresh(self._args()) == 1
        assert any("schedule_daily.py" in c[0] for c in calls)


# --------------------------------------------------------------------- 日更补数
class TestRefreshNowPartialDay:
    """当日「日期存在但板块没发全」时，refresh_now 必须再抓一次，而不是只重建快照。"""

    def _args(self):
        import argparse

        return argparse.Namespace(dry_run=False, no_log=True, max_days=10, full_findings=False)

    def test_partial_day_triggers_resync(self, monkeypatch, p1_env):
        import importlib.util
        import sys
        from pathlib import Path as _P

        root = _P(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("refresh_now_mod", root / "scripts" / "refresh_now.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["refresh_now_mod"] = mod
        spec.loader.exec_module(mod)

        calls: list[list[str]] = []

        def fake_run(argv):
            calls.append(list(argv))
            return 0, "[fake] ok"

        partial_info = {
            "asof": "2026-11-30", "missing_days": [], "partial_day": "2026-11-30",
            "partial_boards": 11, "rows": [{"stale": True}],
        }
        done_info = dict(partial_info, partial_day=None, partial_boards=None)

        infos = [partial_info, done_info, done_info]

        monkeypatch.setattr(mod.check_fresh, "inspect", lambda *a, **k: infos.pop(0))
        monkeypatch.setattr(mod, "_run", fake_run)

        code = mod._run_refresh(self._args())
        assert code == 0
        assert any(c[0].endswith("schedule_daily.py") and "2026-11-30" in c for c in calls),             "板块未发全时必须重新抓这一天"
        assert calls[-1][0].endswith("build_p8_snapshot.py")

    def test_partial_day_still_partial_returns_1(self, monkeypatch, p1_env):
        import importlib.util
        import sys
        from pathlib import Path as _P

        root = _P(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("refresh_now_mod2", root / "scripts" / "refresh_now.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["refresh_now_mod2"] = mod
        spec.loader.exec_module(mod)

        calls: list[list[str]] = []
        monkeypatch.setattr(mod, "_run", lambda argv: (calls.append(list(argv)), (0, ""))[1])
        partial = {"asof": "2026-11-30", "missing_days": [], "partial_day": "2026-11-30",
                   "partial_boards": 11, "rows": [{"stale": True}]}
        monkeypatch.setattr(mod.check_fresh, "inspect", lambda *a, **k: dict(partial))

        assert mod._run_refresh(self._args()) == 1
        assert any("schedule_daily.py" in c[0] for c in calls)
