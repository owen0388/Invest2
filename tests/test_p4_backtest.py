"""P4 回测与 ETF 映射测试：分轨隔离、调仓可审计、成本敏感性、as-of 门槛。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.backtest import TRACKS, BtContext, simulate
from app.research.etf_map import (
    MIN_AMOUNT_20D,
    MIN_LISTED_DAYS,
    EtfMeta,
    EtfResolver,
)


def _context(days: int = 80, boards: int = 5) -> BtContext:
    ctx = BtContext()
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=days)]
    ctx.dates = dates
    columns = [f"csi:{i:06d}.SH" for i in range(boards)]
    # 确定性价格：不同板块不同斜率，保证排名有区分
    close = pd.DataFrame(
        {
            col: 100.0 * np.exp(np.linspace(0, 0.05 * (i + 1), days))
            for i, col in enumerate(columns)
        },
        index=dates,
    )
    ctx.board_close = close
    ctx.board_ret = close.pct_change()

    rows = []
    for day in dates:
        for i, col in enumerate(columns):
            rows.append(
                {
                    "trade_date": day,
                    "board_id": col,
                    "caliber": "csi_exact",
                    "level": "L1",
                    "composite_pct": (i + 1) / boards,
                    "q_ret60_pct": (boards - i) / boards,
                }
            )
    ctx.comp = pd.DataFrame(rows)
    ctx.tracks = {"A": columns}
    ctx.tracks.update({k: [] for k in TRACKS if k != "A"})
    ctx._score_matrix = {
        ("A", "composite_pct"): ctx.comp.pivot(index="trade_date", columns="board_id", values="composite_pct"),
        ("A", "q_ret60_pct"): ctx.comp.pivot(index="trade_date", columns="board_id", values="q_ret60_pct"),
    }
    ctx.rebalance = {
        "W": [d for i, d in enumerate(dates) if i % 5 == 0],
        "M": [d for i, d in enumerate(dates) if i % 20 == 0],
    }
    ctx.bench = {tag: pd.Series({d: 100 + i * 0.1 for i, d in enumerate(dates)}) for tag in ("000300", "000985")}
    return ctx


class TestSimulate:
    def test_selects_top_n_and_records_snapshot(self):
        ctx = _context()
        out = simulate(ctx, "A", "W", variant="composite", segment="full")
        assert out["metrics"]["periods"] > 10
        first = out["periods"][0]
        assert first["n_selected"] == TRACKS["A"]["top"]
        assert first["score_snapshot"], "必须记录选板日的复合分数快照"
        # composite_pct 最高的是最后一个板块
        assert "csi:000004.SH" in first["selected"]

    def test_single_factor_uses_ret60(self):
        ctx = _context()
        out = simulate(ctx, "A", "W", variant="single_factor", segment="full")
        first = out["periods"][0]
        # q_ret60_pct 与 composite 方向相反，选出的应是低编号板块
        assert "csi:000000.SH" in first["selected"]

    def test_equal_weight_holds_whole_track(self):
        ctx = _context()
        out = simulate(ctx, "A", "W", variant="equal", segment="full")
        assert out["periods"][0]["n_selected"] == len(ctx.tracks["A"])

    def test_random_reproducible_with_seed(self):
        ctx = _context()
        a = simulate(ctx, "A", "W", variant="random", segment="full", seed=42)
        b = simulate(ctx, "A", "W", variant="random", segment="full", seed=42)
        c = simulate(ctx, "A", "W", variant="random", segment="full", seed=7)
        assert a["periods"][0]["selected"] == b["periods"][0]["selected"]
        assert a["metrics"]["ann_return"] == b["metrics"]["ann_return"]
        assert a["periods"][0]["selected"] != c["periods"][0]["selected"]

    def test_cost_sensitivity_is_monotonic(self):
        ctx = _context()
        cheap = simulate(ctx, "A", "W", variant="composite", segment="full", cost=0.0005)
        base = simulate(ctx, "A", "W", variant="composite", segment="full", cost=0.001)
        rich = simulate(ctx, "A", "W", variant="composite", segment="full", cost=0.0015)
        assert cheap["metrics"]["total_return"] >= base["metrics"]["total_return"] >= rich["metrics"]["total_return"]
        assert cheap["metrics"]["avg_turnover"] == pytest.approx(rich["metrics"]["avg_turnover"], abs=1e-9)

    def test_segment_filter(self):
        ctx = _context(days=120)
        full = simulate(ctx, "A", "W", variant="composite", segment="full")
        # 上下文只有 2020 年的数据：2023-2026 段应为空
        late = simulate(ctx, "A", "W", variant="composite", segment="2023-2026")
        assert full["metrics"]["periods"] > 0
        assert late["metrics"] == {}

    def test_track_pools_are_disjoint(self):
        assert TRACKS["A"]["caliber"] == "csi_exact" and TRACKS["A"]["level"] == "L1"
        assert TRACKS["B"]["caliber"] == "csi_exact" and TRACKS["B"]["level"] == "L2"
        assert TRACKS["C"]["caliber"] == "sw_upper_bound" and TRACKS["C"]["level"] == "L1"
        # 轨道池的前缀不同，构造上不可能混选
        assert TRACKS["A"]["caliber"] != TRACKS["C"]["caliber"]


def _resolver() -> EtfResolver:
    r = EtfResolver()
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-02", periods=120)]
    r._trade_dates = dates
    r._date_index = {d: i for i, d in enumerate(dates)}
    r._meta = {}
    r._holdings = {}
    r._board_members = {}
    r._loaded = True
    members = {f"{600000 + i}.SH" for i in range(10)}
    r._board_members["csi:000932.SH"] = {dates[100]: members}
    return r


def _add_etf(r: EtfResolver, code: str, *, first_idx: int, amount: float, weights: dict[str, float], ann: str):
    r._meta[code] = EtfMeta(
        ts_code=code,
        name=code,
        benchmark="",
        first_date=r._trade_dates[first_idx],
        last_date=r._trade_dates[-1],
        amount_ma20={d: amount for d in r._trade_dates},
    )
    r._holdings[code] = [(ann, weights)]


class TestEtfAsOf:
    def test_picks_valid_etf(self):
        r = _resolver()
        weights = {f"{600000 + i}.SH": 0.07 for i in range(10)}
        _add_etf(r, "512000.SH", first_idx=0, amount=MIN_AMOUNT_20D * 3, weights=weights, ann=r._trade_dates[95])
        res = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert res.etf_code == "512000.SH"
        assert res.overlap is not None and res.overlap > 0.5

    def test_rejects_too_new_etf(self):
        r = _resolver()
        weights = {f"{600000 + i}.SH": 0.07 for i in range(10)}
        _add_etf(r, "512001.SH", first_idx=100 - (MIN_LISTED_DAYS - 5), amount=MIN_AMOUNT_20D * 3,
                 weights=weights, ann=r._trade_dates[95])
        res = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert res.etf_code is None
        assert "上市" in res.reason

    def test_rejects_illiquid_etf(self):
        r = _resolver()
        weights = {f"{600000 + i}.SH": 0.07 for i in range(10)}
        _add_etf(r, "512002.SH", first_idx=0, amount=MIN_AMOUNT_20D / 10, weights=weights, ann=r._trade_dates[95])
        res = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert res.etf_code is None

    def test_rejects_wrong_sector(self):
        r = _resolver()
        # 前十大全是别的行业 → 纯度 0
        weights = {f"{900000 + i}.SZ": 0.08 for i in range(10)}
        _add_etf(r, "512003.SH", first_idx=0, amount=MIN_AMOUNT_20D * 3, weights=weights, ann=r._trade_dates[95])
        res = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert res.etf_code is None

    def test_rejects_partial_sector(self):
        """纯度够但占净值比例不够（半个行业的 ETF）也要拒。"""
        r = _resolver()
        weights = {f"{600000 + i}.SH": 0.03 for i in range(4)}
        weights.update({f"{900000 + i}.SZ": 0.10 for i in range(6)})
        _add_etf(r, "512004.SH", first_idx=0, amount=MIN_AMOUNT_20D * 3, weights=weights, ann=r._trade_dates[95])
        res = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert res.etf_code is None

    def test_future_announcement_not_used(self):
        """持仓公告日晚于 as_of 时不可用（禁止用未来持仓回测历史）。"""
        r = _resolver()
        weights = {f"{600000 + i}.SH": 0.07 for i in range(10)}
        _add_etf(r, "512005.SH", first_idx=0, amount=MIN_AMOUNT_20D * 3, weights=weights,
                 ann=r._trade_dates[110])
        res = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert res.etf_code is None

    def test_resolution_is_cached_and_auditable(self):
        r = _resolver()
        weights = {f"{600000 + i}.SH": 0.07 for i in range(10)}
        _add_etf(r, "512006.SH", first_idx=0, amount=MIN_AMOUNT_20D * 3, weights=weights, ann=r._trade_dates[95])
        first = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        second = r.resolve("csi:000932.SH", "csi", r._trade_dates[100])
        assert first is second
        payload = first.as_dict()
        assert payload["as_of_date"] == r._trade_dates[100]
        assert payload["holding_end_date"] == r._trade_dates[95]
        assert "占净值" in payload["reason"]
