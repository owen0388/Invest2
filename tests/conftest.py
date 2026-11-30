"""pytest 公共夹具。

原则：每个用例使用独立临时 SQLite 库，绝不复用 ``data/meta.db``，避免测试污染
真实审计数据。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND = PROJECT_ROOT / "backend"
for path in (str(BACKEND), str(PROJECT_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "meta.db"


@pytest.fixture()
def session(db_path: Path):
    from app.db.sqlite import init_db, reset_engine_cache, session_scope

    reset_engine_cache()
    init_db(db_path)
    with session_scope(db_path) as s:
        yield s
    reset_engine_cache()


@pytest.fixture()
def settings(tmp_path: Path):
    from app.core.config import Settings

    return Settings(
        data_dir=tmp_path / "data",
        tushare_token="t" * 40,
        news_min_interval=0.0,
        news_max_interval=0.0,
        news_daily_request_limit=10,
        http_trust_env=False,
    )


@pytest.fixture()
def p1_env(tmp_path: Path, monkeypatch):
    """P1 专用隔离环境：独立 DATA_DIR + 独立 meta.db，禁止碰真实数据湖。"""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "p1data"))
    monkeypatch.setenv("TUSHARE_TOKEN", "t" * 40)
    from app.core import config
    from app.db import sqlite

    config.get_settings.cache_clear()
    sqlite.reset_engine_cache()
    settings = config.get_settings()
    settings.ensure_dirs()
    sqlite.init_db(settings.db_path)
    yield settings
    config.get_settings.cache_clear()
    sqlite.reset_engine_cache()
