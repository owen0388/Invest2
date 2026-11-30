"""P7 角色画像：as-of 无前视、多标签一致性、k<N 按现金计、参数无寻优。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.roles import (
    DEBT_CEILING,
    ELASTIC_NP_PCT,
    LEADER_RET_PCT,
    LOOKBACK_DAYS,
    ROLE_ORDER,
    build_role_snapshot,
    label_roles,
)


def _frame(n: int = 10) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    return pd.DataFrame({
        "ts_code": [f"{i:06d}.SZ" for i in range(n)],
        "ret20": rng.normal(0.02, 0.08, n),
        "dd20": rng.uniform(0, 0.1, n),
        "circ_mv": rng.uniform(50, 1000, n),
        "amt20": rng.uniform(50, 2000, n),
        "roe_yearly": rng.normal(8, 6, n),
        "np_yoy": rng.normal(10, 40, n),
        "profit_dedt": rng.uniform(1e6, 1e9, n),
        "debt_to_assets": rng.uniform(20, 70, n),
        "n_cashflow_act": rng.uniform(1e6, 1e8, n),
    })


class TestParamsLocked:
    def test_lookback_locked(self):
        assert LOOKBACK_DAYS == 20

    def test_thresholds_locked(self):
        assert LEADER_RET_PCT == 0.70
        assert ELASTIC_NP_PCT == 0.70
        assert DEBT_CEILING == 85.0, "负债率单位是百分数，阈值必须是 85 而不是 0.85"

    def test_role_order(self):
        assert ROLE_ORDER == ("leader", "core", "elastic")

    def test_no_grid_search_in_module(self):
        import inspect

        from app.research import roles

        src = inspect.getsource(roles)
        for token in ("for lookback in", "itertools.product", "for pct in", "np.arange(0.5"):
            assert token not in src


class TestMultiLabel:
    def test_labels_are_independent(self):
        df = _frame(40)
        out = label_roles(df)
        both = out["is_leader"] & out["is_core"]
        assert both.sum() > 0, "多标签设计下应存在同时是 leader 与 core 的股票"
        # 不是互斥切分：互斥的话所有标签数量之和应等于样本数
        total = sum(int(out[f"is_{r}"].sum()) for r in (*ROLE_ORDER, "follow", "excluded"))
        assert total != len(out)

    def test_excluded_vetoes_all_roles(self):
        df = _frame(6)
        df.loc[0, "debt_to_assets"] = 99.0
        out = label_roles(df)
        assert bool(out.loc[0, "is_excluded"]) is True
        for r in ROLE_ORDER:
            assert bool(out.loc[0, f"is_{r}"]) is False
        assert bool(out.loc[0, "is_follow"]) is False

    def test_negative_profit_excluded(self):
        df = _frame(4)
        df.loc[1, "profit_dedt"] = -1.0
        out = label_roles(df)
        assert bool(out.loc[1, "is_excluded"])

    def test_negative_ocf_excluded(self):
        df = _frame(4)
        df.loc[2, "n_cashflow_act"] = -1.0
        out = label_roles(df)
        assert bool(out.loc[2, "is_excluded"])

    def test_follow_is_residual(self):
        df = _frame(30)
        out = label_roles(df)
        residual = ~(out["is_leader"] | out["is_core"] | out["is_elastic"]) & ~out["is_excluded"]
        assert (out["is_follow"] == residual).all()

    def test_leader_needs_low_drawdown(self):
        """涨幅第一但回撤最大 → 不应是 leader。"""
        df = pd.DataFrame({
            "ts_code": ["a", "b", "c", "d"],
            "ret20": [0.30, 0.10, 0.05, 0.01],
            "dd20": [0.50, 0.01, 0.02, 0.03],   # a 涨幅最高但回撤远大于中位数
            "circ_mv": [100, 100, 100, 100],
            "amt20": [100, 100, 100, 100],
            "roe_yearly": [5, 5, 5, 5],
            "np_yoy": [1, 1, 1, 1],
            "profit_dedt": [1, 1, 1, 1],
            "debt_to_assets": [30, 30, 30, 30],
            "n_cashflow_act": [1, 1, 1, 1],
        })
        out = label_roles(df)
        assert bool(out.loc[0, "is_leader"]) is False


class TestNoLookahead:
    def test_future_prices_cannot_change_labels(self):
        """角色只用 ret20/dd20 等回看列；把「未来收益」塞进去也不该改变任何标签。"""
        df = _frame(20)
        base = label_roles(df.copy())
        mutated = df.copy()
        mutated["fwd_ret_20"] = np.random.default_rng(1).normal(0, 0.1, len(mutated))
        after = label_roles(mutated)
        for r in (*ROLE_ORDER, "follow", "excluded"):
            assert base[f"is_{r}"].equals(after[f"is_{r}"])


class TestRoleSnapshotSchema:
    def test_snapshot_labels_are_boolean(self):
        df = pd.read_parquet  # noqa: F841  - 仅说明来源
        from app.db.lake import read_dataset

        snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
        if snap.empty:
            pytest.skip("角色快照为空")
        for c in ("is_leader", "is_core", "is_elastic", "is_follow", "is_excluded"):
            assert c in snap.columns
            assert snap[c].dtype == bool, f"{c} 必须是布尔标签，不是分数"

    def test_no_forbidden_semantic_columns(self):
        from app.db.lake import read_dataset

        snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
        if snap.empty:
            pytest.skip("角色快照为空")
        bad = [c for c in snap.columns if any(
            k in c.lower() for k in ("score", "rating", "recommend", "target_price", "buy"))]
        assert bad == [], f"角色输出不得含推荐语义字段：{bad}"

    def test_snapshot_only_on_rebalance_dates(self):
        from app.db.lake import read_dataset

        snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
        sel = read_dataset("p6_turnover_periods", "findings", date_col="rebalance_date")
        if snap.empty or sel.empty:
            pytest.skip("数据不足")
        wb = set(sel[sel["group"] == "W-buffer"]["rebalance_date"].astype(str))
        assert set(snap["trade_date"].astype(str).unique()) <= wb
