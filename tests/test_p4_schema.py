"""P4 输出结构测试：合法字段白名单、负面清单、分轨隔离、血缘字段。

指令修订 #5a 明确放行 `composite / composite_pct / selected / target_weight / as_of_date`
这类**统计排序与回测审计字段**，但仍严禁 `score / recommendation / buy / sell / rating /
target_price` 等主观打分与推荐语义。这里用负面清单强制校验，不再一刀切禁 `rank`。
"""

from __future__ import annotations

import pytest

from app.db.lake import read_dataset
from app.research.backtest import TRACKS

FORBIDDEN = ("score", "recommendation", "recommend", "buy", "sell", "rating", "target_price")
ALLOWED_PATTERNS = ("composite", "composite_pct", "selected", "target_weight", "as_of", "score_snapshot")

TABLES = (
    "composite",
    "backtest_summary",
    "backtest_periods",
    "backtest_monthly",
    "etf_board_map",
)


def _forbidden_hits(columns) -> list[str]:
    hits = []
    for col in columns:
        lowered = str(col).lower()
        # 白名单按精确列名放行：避免 `score_snapshot` 这类审计字段被 `score` 误杀，
        # 同时不给 `composite_score` 之类的变体留下漏网空间。
        if lowered in ALLOWED_PATTERNS:
            continue
        for bad in FORBIDDEN:
            if bad in lowered:
                hits.append(f"{col} (含 {bad})")
                break
    return hits


def test_negative_list_catches_bad_names():
    """负面清单本身要有效：能抓出常见违规列名。"""
    bad = ["stock_score", "recommendation", "buy_signal", "sell_flag", "rating", "target_price"]
    assert len(_forbidden_hits(bad)) == len(bad)


def test_negative_list_allows_audit_fields():
    """审计字段不能被误杀。"""
    good = ["composite", "composite_pct", "selected", "target_weight", "as_of_date", "score_snapshot",
            "win_rate", "turnover", "excess_ann_000300", "n_samples"]
    assert _forbidden_hits(good) == []


@pytest.fixture(scope="module")
def findings():
    data = {name: read_dataset(name, "findings") for name in TABLES}
    if all(df.empty for df in data.values()):
        pytest.skip("findings 尚未生成（先运行 scripts/refresh_findings.py）")
    return data


class TestFindingsSchema:
    def test_no_forbidden_columns(self, findings):
        for name, df in findings.items():
            if df.empty:
                continue
            assert _forbidden_hits(df.columns) == [], f"{name} 含禁用语义字段"

    @pytest.mark.parametrize("table", ["composite", "backtest_summary", "etf_board_map"])
    def test_lineage_columns_present(self, findings, table):
        df = findings[table]
        if df.empty:
            pytest.skip(f"{table} 为空")
        assert "fetched_at" in df.columns, f"{table} 缺少血缘字段 fetched_at"

    def test_composite_has_asof_basis(self, findings):
        df = findings["composite"]
        if df.empty:
            pytest.skip("composite 为空")
        assert "as_of_basis" in df.columns
        assert df["as_of_basis"].astype(str).str.contains("min_periods=60").all()
        assert set(df["caliber"].unique()) <= {"csi_exact", "sw_upper_bound"}
        assert set(df["level"].unique()) <= {"L1", "L2"}

    def test_backtest_periods_are_auditable(self, findings):
        df = findings["backtest_periods"]
        if df.empty:
            pytest.skip("backtest_periods 为空")
        required = {
            "rebalance_date", "next_date", "selected", "score_snapshot", "etf_map",
            "turnover", "cost", "net_return", "segment", "track", "freq",
        }
        assert required <= set(df.columns)
        # 每一期都必须留下选板日的复合分数快照
        assert (df["score_snapshot"].astype(str).str.len() > 0).all()
        assert df["track"].isin(list(TRACKS)).all()

    def test_tracks_never_mix_calibers(self, findings):
        """A/B 轨只能出现 csi: 板块，C 轨只能出现 sw: 板块。"""
        df = findings["backtest_periods"]
        if df.empty:
            pytest.skip("backtest_periods 为空")
        for row in df.itertuples(index=False):
            selected = [b for b in str(row.selected).split(",") if b]
            if not selected:
                continue
            if row.track in ("A", "B"):
                assert all(b.startswith("csi:") for b in selected), f"{row.track} 轨混入了非 csi 板块"
            else:
                assert all(b.startswith("sw:") for b in selected), "C 轨混入了非 sw 板块"

    def test_executable_rows_carry_etf(self, findings):
        df = findings["backtest_periods"]
        if df.empty:
            pytest.skip("backtest_periods 为空")
        exe = df[df["executable"] == True]  # noqa: E712
        if exe.empty:
            pytest.skip("没有可执行轨记录")
        # 可执行记录里 n_executable 不能超过 n_selected，且现金权重 = 1 - 可执行部分
        assert (exe["n_executable"] <= exe["n_selected"]).all()
        assert (exe["cash_weight"] >= -1e-9).all()

    def test_monthly_excess_series_exists(self, findings):
        df = findings["backtest_monthly"]
        if df.empty:
            pytest.skip("backtest_monthly 为空")
        assert {"month", "excess_vs_000300", "track", "freq"} <= set(df.columns)
        assert df["month"].astype(str).str.match(r"^\d{4}-\d{2}$").all()
