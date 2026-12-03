"""P8 快照层：锚点、分位区间、区间状态与 P7 规则一致性。"""

from __future__ import annotations

import numpy as np
import pytest

from app.db.lake import read_dataset
from app.p8.rules import ENTRY_TOP, EXIT_TOP, latest_period, pool_cutoffs, pool_status
from app.p8.snapshot import anchor_date

FORBIDDEN = ("score", "rating", "recommend", "target_price", "opportunity_score", "total_score")
ALLOWED_PCT_SUFFIX = "_pct"


def _board() -> "pd.DataFrame":  # noqa: F821
    df = read_dataset("p8_board_rank", "research", date_col="trade_date")
    if df.empty:
        pytest.skip("板块榜未生成")
    return df


class TestAnchor:
    def test_anchor_is_latest_complete_day(self):
        """锚点不是 max(trade_date)，而是最近的**完整**交易日。

        收盘后 sw_daily 常常还没发布，board_trend 当天只有十几个板块；
        这时锚点必须回退，否则看板会展示一个残缺日的「市场状态」。
        """
        from app.p8.rules import MIN_BOARDS_FOR_COMPLETE_DAY

        trend = read_dataset("board_trend", "research", date_col="trade_date")
        if trend.empty:
            pytest.skip("无行情")
        day = anchor_date()
        cov = trend.groupby(trend["trade_date"].astype(str))["board_id"].nunique()
        assert int(cov.get(day, 0)) >= MIN_BOARDS_FOR_COMPLETE_DAY, f"锚点 {day} 只有 {cov.get(day)} 个板块"
        # 锚点之后不应存在「同样完整但更晚」的交易日
        later = [d for d, n in cov.items() if d > day and int(n) >= MIN_BOARDS_FOR_COMPLETE_DAY]
        assert not later, f"锚点落后于更晚的完整交易日 {later}"

    def test_snapshot_is_single_day(self):
        df = _board()
        assert df["trade_date"].nunique() == 1


class TestBoardRank:
    def test_rows_match_composite(self):
        df = _board()
        comp = read_dataset("composite", "findings", start=str(df["trade_date"].iloc[0]),
                            end=str(df["trade_date"].iloc[0]), date_col="trade_date")
        assert len(df) == len(comp)

    def test_percentiles_within_range(self):
        df = _board()
        for col in ("strength_pct", "trend20_pct", "trend60_pct", "breadth_pct",
                    "crowding_pct", "turn_pct", "valuation_pct", "ep_pct"):
            s = df[col].dropna()
            assert not s.empty, f"{col} 全空"
            assert s.min() >= 0 and s.max() <= 100, f"{col} 越界"

    def test_executable_means_has_etf(self):
        df = _board()
        with_etf = df["etf_code"].notna()
        assert (df.loc[df["executable"], "etf_code"].notna()).all()
        # 不可执行的板块现金空位必须是 1.0
        assert np.allclose(df.loc[~df["executable"], "cash_slot_share"].astype(float), 1.0)
        assert np.allclose(df.loc[df["executable"], "cash_slot_share"].astype(float), 0.0)
        assert with_etf.sum() >= int(df["executable"].sum())


class TestZones:
    def test_zone_vocabulary(self):
        df = _board()
        assert set(df["zone_status"].unique()) <= {"Top2 进场区", "持仓区", "Top5 出场区", "观望"}

    def test_entry_means_top2_and_not_held(self):
        df = _board()
        lp = latest_period(str(df["trade_date"].iloc[0]))
        held = set(lp.get("holdings") or [])
        entry = df[df["zone_status"] == "Top2 进场区"]
        # 大池按前 20% 缩放（rules.pool_cutoffs），不能一律按 Top2 断言
        limits = [pool_cutoffs(int(n))[0] for n in entry["pool_size"]]
        assert all(float(r) <= float(lim) for r, lim in zip(entry["pool_rank"], limits))
        assert not entry["board_id"].isin(held).any()

    def test_exit_means_held_but_out_of_top5(self):
        df = _board()
        lp = latest_period(str(df["trade_date"].iloc[0]))
        held = set(lp.get("holdings") or [])
        exit_ = df[df["zone_status"] == "Top5 出场区"]
        if exit_.empty:
            pytest.skip("本期无出场板块")
        assert exit_["board_id"].isin(held).all()
        limits = [pool_cutoffs(int(n))[1] for n in exit_["pool_size"]]
        assert all(float(r) > float(lim) for r, lim in zip(exit_["pool_rank"], limits))

    def test_in_pool_matches_holdings(self):
        df = _board()
        lp = latest_period(str(df["trade_date"].iloc[0]))
        held = set(lp.get("holdings") or [])
        assert set(df.loc[df["in_pool"], "board_id"]) == held

    def test_weeks_in_pool_positive_only_for_held(self):
        df = _board()
        assert (df.loc[df["weeks_in_pool"] > 0, "in_pool"]).all()


class TestStockRank:
    def _stock(self):
        df = read_dataset("p8_stock_rank", "research", date_col="trade_date")
        if df.empty:
            pytest.skip("个股榜未生成")
        return df

    def test_excluded_iff_has_risk_tag(self):
        df = self._stock()
        has_tag = df["risk_tags"].fillna("").astype(str).str.len() > 0
        assert (df["is_excluded"].astype(bool) == has_tag).all()

    def test_role_tags_consistent(self):
        df = self._stock()
        for tag, col in (("leader", "is_leader"), ("core", "is_core"), ("elastic", "is_elastic")):
            hit = df["role_tags"].fillna("").str.contains(tag)
            assert (hit == df[col].astype(bool)).all()

    def test_forward_close_rebases_to_latest_factor(self):
        """前复权：``close × adj_t / adj_latest``。锚点晚于或等于最新因子日，
        因此展示价不得高于真实价（写反公式会把价格放大，这是必须锁死的方向）。"""
        df = self._stock()
        ratio = (df["v_close_fwd"] / df["price"].replace(0, np.nan)).dropna()
        assert (ratio <= 1.0 + 1e-9).all(), "前复权价高于真实价：公式写反了"
        assert (ratio > 0).all()
        # 绝大多数股票在锚点没有新的除权，比例应为 1
        assert float((ratio > 0.999).mean()) > 0.9

    def test_no_forbidden_columns(self):
        df = self._stock()
        for c in df.columns:
            low = c.lower()
            if low.endswith(ALLOWED_PCT_SUFFIX):
                continue
            for bad in FORBIDDEN:
                assert bad not in low, f"字段 {c} 含禁用语义 {bad}"


class TestEtfRank:
    def test_only_mapped_etfs(self):
        df = read_dataset("p8_etf_rank", "research", date_col="trade_date")
        if df.empty:
            pytest.skip("ETF 榜未生成")
        assert df["etf_code"].notna().all()
        emap = read_dataset("etf_board_map", "findings")
        assert set(df["etf_code"]).issubset(set(emap["etf_code"].dropna()))

    def test_cost_hint_declared(self):
        df = read_dataset("p8_etf_rank", "research", date_col="trade_date")
        if df.empty:
            pytest.skip("ETF 榜未生成")
        from app.p8.discipline import etf_gap_hint

        gap = etf_gap_hint()
        assert gap is not None
        assert float(df["cost_hint_annual"].iloc[0]) == pytest.approx(gap)


class TestPoolStatusPure:
    def test_zone_rules_on_synthetic_frame(self):
        import pandas as pd

        df = pd.DataFrame({
            "board_id": ["a", "b", "c", "d"],
            "caliber": ["csi_exact"] * 4,
            "level": ["L1"] * 4,
            "strength_pct": [99.0, 80.0, 40.0, 10.0],
            "etf_code": [None] * 4,
            "executable": [False] * 4,
            "cash_slot_share": [1.0] * 4,
        })
        out = pool_status(df, str(pd.Timestamp.utcnow().date()))
        assert out["pool_rank"].tolist() == [1.0, 2.0, 3.0, 4.0]
        assert set(out["zone_status"]) <= {"Top2 进场区", "持仓区", "Top5 出场区", "观望"}


class TestBoardDeviation:
    def test_column_renamed_from_tracking_error(self):
        """「对板指偏离」不是跟踪误差：字段必须是 board_deviation，且旧名不再出现。"""
        df = read_dataset("p8_etf_rank", "research", date_col="trade_date")
        if df.empty:
            pytest.skip("ETF 榜未生成")
        assert "board_deviation" in df.columns
        assert "tracking_error" not in df.columns
        s = df["board_deviation"].dropna()
        if not s.empty:
            assert (s >= 0).all(), "标准差不可能为负"
