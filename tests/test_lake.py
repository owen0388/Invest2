"""数据湖（Parquet + DuckDB）读写与血缘字段测试。"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from app.db import lake


@pytest.fixture()
def lake_root(tmp_path, monkeypatch):
    from app.core import config

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    config.get_settings.cache_clear()
    settings = config.get_settings()
    yield settings
    config.get_settings.cache_clear()


def test_write_adds_source_and_fetched_at(lake_root):
    df = pd.DataFrame({"ts_code": ["600000.SH", "000001.SZ"], "close": [10.1, 12.3]})
    path = lake.write_parquet(df, "raw", "unit/sample", source="pytest")

    assert path.exists()
    stored = lake.read_parquet("raw", "unit/sample")
    assert set(stored.columns) >= {"ts_code", "close", "source", "fetched_at"}
    assert (stored["source"] == "pytest").all()
    assert stored["fetched_at"].notna().all()


def test_sidecar_manifest(lake_root):
    df = pd.DataFrame({"a": [1, 2, 3]})
    path = lake.write_parquet(df, "normalized", "unit/meta", source="pytest")
    manifest = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert manifest["rows"] == 3
    assert manifest["layer"] == "normalized"
    assert manifest["source"] == "pytest"
    assert "fetched_at" in manifest


def test_query_sql_over_lake(lake_root):
    if not lake.duckdb_available():
        pytest.skip("duckdb 不可用")
    df = pd.DataFrame({"trade_date": ["20260101", "20260102"], "pct_chg": [1.5, -0.7]})
    lake.write_parquet(df, "raw", "unit/daily", source="pytest")
    result = lake.query_sql(
        "SELECT count(*) AS n, round(sum(pct_chg), 4) AS total "
        "FROM read_parquet('{lake}/unit/daily.parquet')"
    )
    assert int(result.loc[0, "n"]) == 2
    assert abs(float(result.loc[0, "total"]) - 0.8) < 1e-6


def test_query_sql_rejects_arbitrary_sql(lake_root):
    with pytest.raises(ValueError):
        lake.query_sql("DROP TABLE instrument_master")


def test_invalid_dataset_name_rejected(lake_root):
    with pytest.raises(ValueError):
        lake.parquet_path("raw", "../escape")


def test_unknown_layer_rejected(lake_root):
    with pytest.raises(ValueError):
        lake.layer_dir("gold")


def test_write_jsonl_append(lake_root, tmp_path):
    path = tmp_path / "news.jsonl"
    lake.write_jsonl([{"id": 1}, {"id": 2}], path)
    lake.write_jsonl([{"id": 3}], path)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    assert json.loads(lines[-1])["id"] == 3
