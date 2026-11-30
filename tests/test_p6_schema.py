"""P6 输出结构：BURNED_OOS 标签强制出现、负面清单、血缘字段、IS 边界。"""

from __future__ import annotations

import pandas as pd
import pytest

from app.db.lake import read_dataset
from app.research.splits import IS_END, OOSLeakError, OOS_START, assert_screening_scope

FORBIDDEN = ("score", "recommendation", "recommend", "buy", "sell", "rating", "target_price")
ALLOWED_EXACT = {"composite", "composite_pct", "selected", "target_weight", "as_of", "score_snapshot"}

P6_TABLES = (
    "p6_diagnostic_factors",
    "p6_diagnostic_corr",
    "p6_turnover_diag",
    "p6_turnover_windows",
    "p6_turnover_periods",
    "p6_backtest_v3",
    "p6_backtest_v3_wf",
)


def _forbidden_hits(columns) -> list[str]:
    hits = []
    for col in columns:
        lowered = str(col).lower()
        if lowered in ALLOWED_EXACT:
            continue
        for bad in FORBIDDEN:
            if bad in lowered:
                hits.append(f"{col} (含 {bad})")
                break
    return hits


def test_forbidden_helper_still_catches_bad_names():
    assert _forbidden_hits(["buy_signal", "rating"]) == ["buy_signal (含 buy)", "rating (含 rating)"]
    assert _forbidden_hits(["composite_pct", "score_snapshot"]) == []


class TestBurnOOSLabel:
    @pytest.fixture(scope="class")
    def tables(self):
        data = {}
        for name in P6_TABLES:
            try:
                data[name] = read_dataset(name, "findings")
            except Exception:  # noqa: BLE001 - 表可能不存在
                data[name] = pd.DataFrame()
        return data

    def test_turnover_rows_after_oos_are_labelled(self, tables):
        df = tables["p6_turnover_diag"]
        if df.empty:
            pytest.skip("换手诊断表为空")
        assert "oos_label" in df.columns
        post = df[df["segment"] == "BURNED_OOS"]
        if not post.empty:
            assert (post["oos_label"] == "BURNED_OOS").all()
        pre = df[df["segment"] == "IS"]
        if not pre.empty:
            assert (pre["oos_label"].fillna("") == "").all()

    def test_v3_rows_after_oos_are_labelled(self, tables):
        df = tables["p6_backtest_v3"]
        if df.empty:
            pytest.skip("V3 表为空")
        assert "oos_label" in df.columns
        post = df[df["segment"] == "BURNED_OOS"]
        if not post.empty:
            assert (post["oos_label"] == "BURNED_OOS").all(), "BURNED_OOS 段必须带标签"

    def test_no_burned_oos_row_is_labelled_empty(self, tables):
        """反向检查：不允许把 BURNED_OOS 段偷偷当成干净样本。"""
        for name in ("p6_turnover_diag", "p6_backtest_v3"):
            df = tables[name]
            if df.empty or "segment" not in df.columns:
                continue
            bad = df[(df["segment"] == "BURNED_OOS") & (df["oos_label"].fillna("") == "")]
            assert bad.empty, f"{name} 存在未打 BURNED_OOS 标签的后段行"


class TestSchema:
    def test_no_forbidden_columns(self):
        for name in P6_TABLES:
            try:
                df = read_dataset(name, "findings")
            except Exception:  # noqa: BLE001
                continue
            if df.empty:
                continue
            assert _forbidden_hits(df.columns) == [], f"{name} 含禁用语义字段"

    def test_lineage_columns(self):
        for name in ("p6_diagnostic_factors", "p6_turnover_diag", "p6_backtest_v3"):
            try:
                df = read_dataset(name, "findings")
            except Exception:  # noqa: BLE001
                continue
            if df.empty:
                continue
            assert "fetched_at" in df.columns, f"{name} 缺血缘字段"

    def test_fundamental_has_asof_basis(self):
        df = read_dataset("board_fundamental", "research", date_col="trade_date")
        if df.empty:
            pytest.skip("board_fundamental 为空")
        assert "as_of_basis" in df.columns
        basis = df["as_of_basis"].astype(str)
        assert basis.str.contains("f_ann_date").all()
        assert basis.str.contains("same_end_date").all()
        assert set(df["caliber"].unique()) <= {"csi_exact", "sw_upper_bound"}
        assert set(df["level"].unique()) <= {"L1", "L2"}

    def test_fundamental_covers_both_calibers(self):
        df = read_dataset("board_fundamental", "research", date_col="trade_date")
        if df.empty:
            pytest.skip("board_fundamental 为空")
        assert df["caliber"].nunique() == 2, "双口径必须都存在，且不得合并"


class TestISBoundary:
    def test_diagnostic_never_reaches_burned_oos(self):
        """体检样本的日期上界必须 <= IS_END——这是「只用 IS 段」的可审计证据。"""
        df = read_dataset("p6_diagnostic_factors", "findings")
        if df.empty:
            pytest.skip("体检表为空")
        assert "date_max" in df.columns
        last = df["date_max"].dropna().astype(str).max()
        assert last <= IS_END, f"体检样本触到 {last}，越过了 IS_END"

    def test_guard_raises_on_burned_oos(self):
        df = pd.DataFrame({"trade_date": ["2024-01-02", OOS_START]})
        with pytest.raises(OOSLeakError):
            assert_screening_scope(df, purpose="单测")

    def test_is_end_before_oos_start(self):
        assert IS_END < OOS_START
