"""SQLite 引擎与建表。

* 使用文件级 SQLite（``data/meta.db``），WAL 模式提升并发读性能；
* 引擎按 db_path 缓存，测试可 ``reset_engine_cache()`` 后指向 tmp 库；
* 建表幂等：``init_db()`` 可重复执行。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, inspect
from sqlalchemy.orm import Session, sessionmaker

from ..core.config import get_settings
from .models import Base

_ENGINES: dict[str, Engine] = {}
_SESSIONS: dict[str, sessionmaker[Session]] = {}
# 可重入锁：get_session_factory 内部会再次进入 build_engine（同一线程）
_LOCK = threading.RLock()


def _sqlite_url(db_path: Path) -> str:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_path.as_posix()}"


def build_engine(db_path: Path | str | None = None, echo: bool = False) -> Engine:
    if db_path is None:
        db_path = get_settings().db_path
    path = Path(db_path)
    key = str(path.resolve())
    with _LOCK:
        engine = _ENGINES.get(key)
        if engine is not None:
            return engine
        engine = create_engine(
            _sqlite_url(path),
            echo=echo,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(engine, "connect")
        def _set_pragma(dbapi_connection, _record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        _ENGINES[key] = engine
        return engine


def get_session_factory(db_path: Path | str | None = None) -> sessionmaker[Session]:
    if db_path is None:
        db_path = get_settings().db_path
    key = str(Path(db_path).resolve())
    with _LOCK:
        factory = _SESSIONS.get(key)
        if factory is None:
            factory = sessionmaker(bind=build_engine(db_path), expire_on_commit=False, future=True)
            _SESSIONS[key] = factory
        return factory


@contextmanager
def session_scope(db_path: Path | str | None = None) -> Iterator[Session]:
    factory = get_session_factory(db_path)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db(db_path: Path | str | None = None) -> list[str]:
    """建表（幂等），返回表名列表。"""
    engine = build_engine(db_path)
    Base.metadata.create_all(engine)
    return sorted(inspect(engine).get_table_names())


def reset_engine_cache() -> None:
    """仅测试使用：释放缓存的引擎/会话工厂。"""
    with _LOCK:
        for engine in _ENGINES.values():
            engine.dispose()
        _ENGINES.clear()
        _SESSIONS.clear()


def table_counts(db_path: Path | str | None = None) -> dict[str, int]:
    from sqlalchemy import text

    engine = build_engine(db_path)
    counts: dict[str, int] = {}
    with engine.connect() as conn:
        for table in sorted(inspect(engine).get_table_names()):
            counts[table] = int(conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
    return counts
