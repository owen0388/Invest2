"""P8 只读红线：调用全部接口前后，上游 Layer 1~5 指纹必须一字不变。"""

from __future__ import annotations

import inspect

import pytest

from app.db.lake import read_dataset
from app.p8 import api as p8api
from app.research.findings import table_fingerprint

UPSTREAM = (
    ("signal_stats", "findings"),
    ("composite", "findings"),
    ("backtest_summary", "findings"),
    ("backtest_periods", "findings"),
    ("etf_board_map", "findings"),
    ("p6_turnover_diag", "findings"),
    ("p6_turnover_periods", "findings"),
    ("p7_vehicle_compare", "findings"),
    ("p7_attribution", "findings"),
    ("board_trend", "research"),
    ("board_breadth", "research"),
    ("board_dimension", "research"),
    ("p7_role_snapshot", "research"),
    ("vehicle_quality", "research"),
)


def _snapshot() -> dict[str, str]:
    out: dict[str, str] = {}
    for name, layer in UPSTREAM:
        try:
            df = read_dataset(name, layer)
        except Exception:  # noqa: BLE001
            continue
        if df.empty:
            continue
        out[f"{layer}.{name}"] = table_fingerprint(df)
    return out


def _call_everything() -> None:
    p8api.meta_status()
    p8api.radar()
    p8api.rankings_boards(caliber=None, level=None, zone=None, executable=None,
                          sort="strength_pct", order="desc", limit=20, offset=0)
    p8api.rankings_etfs(caliber=None, level=None, board_id=None, executable=None,
                        max_premium=None, sort="ret20", order="desc", limit=20, offset=0)
    p8api.rankings_stocks(board_id=None, role=None, risk=None, caliber=None,
                          keyword=None, sort="ret20_pct", order="desc", limit=20, offset=0)
    r = p8api.rankings_boards(caliber="csi_exact", level="L1", zone=None, executable=None,
                              sort="strength_pct", order="desc", limit=1, offset=0)
    p8api.board_detail(str(r["rows"][0]["board_id"]), days=60)
    p8api.shadow_ledger(limit=20)
    p8api.methodology()


class TestReadOnly:
    def test_upstream_untouched(self):
        before = _snapshot()
        if not before:
            pytest.skip("上游数据不可用")
        _call_everything()
        after = _snapshot()
        changed = {k: (before[k], after.get(k)) for k in before if before[k] != after.get(k)}
        assert not changed, f"接口调用改动了上游表：{changed}"

    def test_views_module_has_no_write_sql(self):
        from app.p8 import views

        src = inspect.getsource(views)
        for token in ("INSERT INTO", "UPDATE ", "DELETE FROM", "CREATE TABLE", "COPY "):
            assert token not in src.upper().replace("CREATE OR REPLACE VIEW", ""), token

    def test_api_module_imports_no_writer(self):
        from app.p8 import api

        src = inspect.getsource(api)
        for token in ("upsert_year_partition", "replace_year_partition", "to_parquet", "write_text"):
            assert token not in src, f"API 引入了写入路径：{token}"

    def test_snapshot_module_only_writes_p8_tables(self):
        from app.p8 import snapshot

        src = inspect.getsource(snapshot)
        for ds in ("p8_board_rank", "p8_etf_rank", "p8_stock_rank", "p8_dashboard_meta"):
            assert ds in src
        # 不得出现对上游数据集的写调用
        for bad in ("\"composite\"", "\"board_trend\"", "\"p7_role_snapshot\""):
            assert f"upsert_year_partition(chunk, \"research\", {bad}" not in src
