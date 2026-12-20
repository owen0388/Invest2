"""DuckDB 只读视图层。

所有视图都是 ``read_parquet('<glob>')`` 的薄包装，**没有任何写入路径**：
DuckDB 连接以 in-memory 建立，只执行 SELECT。上游 Layer 1~5 的 parquet 不会被修改，
连临时文件也不会落到 ``data/`` 下。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from ..core.config import PROJECT_ROOT
from ..db.lake import layer_dir

MEMORY_LIMIT = "192MB"
THREADS = 2

_LOCK = threading.RLock()
_CACHED_CON: duckdb.DuckDBPyConnection | None = None
_CACHED_FP: tuple[Any, ...] | None = None

# 视图名 -> (层, 数据集, 是否存在)
VIEW_SPECS: dict[str, tuple[str, str]] = {
    # P8 展示快照
    "v_board_rank": ("research", "p8_board_rank"),
    "v_etf_rank": ("research", "p8_etf_rank"),
    "v_stock_rank": ("research", "p8_stock_rank"),
    "v_dashboard_meta": ("research", "p8_dashboard_meta"),
    "v_shadow_log": ("research", "p8_shadow_log"),
    "v_cockpit_snapshot": ("research", "p8_cockpit_snapshot"),
    "v_chain_snapshot": ("research", "p8_chain_snapshot"),
    "v_chain_trend": ("research", "p8_chain_trend"),
    "v_chain_stocks": ("research", "p8_chain_stocks"),
    "v_company_profile": ("research", "p8_company_profile"),
    "v_company_trend": ("research", "p8_company_trend"),
    "v_company_ann": ("research", "p8_company_ann"),
    "v_empirical_board": ("research", "p8_empirical_board"),
    "v_empirical_board_hist": ("research", "p8_empirical_board_hist"),
    "v_empirical_stock": ("research", "p8_empirical_stock"),
    "v_empirical_stock_hist": ("research", "p8_empirical_stock_hist"),
    "v_empirical_chain": ("research", "p8_empirical_chain"),
    "v_empirical_chain_hist": ("research", "p8_empirical_chain_hist"),
    "v_market_regime": ("research", "p8_market_regime"),
    "v_commodity_trend": ("research", "p8_commodity_trend"),
    "v_commodity_map": ("research", "p8_commodity_map"),
    "v_fundamental_delivery": ("research", "p8_fundamental_delivery"),
    "v_top_risk_hist": ("research", "p8_top_risk_hist"),
    "v_zone_shadow": ("findings", "p8_zone_shadow_log"),
    "v_strategy_shadow": ("findings", "p8_strategy_shadow_log"),
    # 上游事实表（只读引用）
    "v_board_trend": ("research", "board_trend"),
    "v_board_breadth": ("research", "board_breadth"),
    "v_board_dimension": ("research", "board_dimension"),
    "v_composite": ("findings", "composite"),
    "v_etf_map": ("findings", "etf_board_map"),
    "v_vehicle_compare": ("findings", "p7_vehicle_compare"),
    "v_turnover_periods": ("findings", "p6_turnover_periods"),
    "v_news_board": ("research", "news_board_signal"),
    "v_caliber_diff": ("research", "caliber_diff"),
    "v_index_daily": ("normalized", "index_daily"),
}


def _glob(layer: str, dataset: str) -> str | None:
    base = layer_dir(layer) / dataset
    if not base.exists():
        return None
    files = list(base.rglob("*.parquet"))
    if not files:
        return None
    return (base / "**" / "*.parquet").as_posix()


def available_views() -> dict[str, bool]:
    return {name: _glob(*spec) is not None for name, spec in VIEW_SPECS.items()}


def fingerprint() -> tuple[Any, ...]:
    """数据目录轻量指纹：基于每个视图对应 parquet 文件的 (路径, 大小, mtime_ns)。

    用于在只读 API 进程内复用 DuckDB 视图连接并在日更同步后自动失效重建。
    """
    sig: list[Any] = []
    for name, (layer, dataset) in VIEW_SPECS.items():
        base = layer_dir(layer) / dataset
        if not base.exists():
            sig.append((name, None))
            continue
        files = sorted(base.rglob("*.parquet"))
        if not files:
            sig.append((name, None))
            continue
        entries = []
        for f in files:
            try:
                st = f.stat()
                entries.append((str(f), st.st_size, st.st_mtime_ns))
            except OSError:
                continue
        sig.append((name, tuple(entries)))
    return tuple(sig)


def reset_cache() -> None:
    """关闭并清空缓存的只读 DuckDB 连接（测试或热切换用）。"""
    global _CACHED_CON, _CACHED_FP
    with _LOCK:
        if _CACHED_CON is not None:
            try:
                _CACHED_CON.close()
            except Exception:  # noqa: BLE001
                pass
        _CACHED_CON = None
        _CACHED_FP = None


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(database=":memory:")
    con.execute(f"SET threads TO {THREADS}")
    con.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
    for name, (layer, dataset) in VIEW_SPECS.items():
        glob = _glob(layer, dataset)
        if glob is None:
            continue
        # union_by_name：年分区之间列可能有增补，按名合并更稳
        con.execute(
            f"CREATE OR REPLACE VIEW {name} AS "
            f"SELECT * FROM read_parquet('{glob}', union_by_name=true)"
        )
    return con


def _get_cached_connection() -> duckdb.DuckDBPyConnection:
    global _CACHED_CON, _CACHED_FP
    fp = fingerprint()
    if _CACHED_CON is not None and _CACHED_FP == fp:
        return _CACHED_CON
    if _CACHED_CON is not None:
        try:
            _CACHED_CON.close()
        except Exception:  # noqa: BLE001
            pass
    _CACHED_CON = connect()
    _CACHED_FP = fp
    return _CACHED_CON


def query(sql: str, params: list[Any] | None = None) -> pd.DataFrame:
    with _LOCK:
        con = _get_cached_connection()
        return con.execute(sql, params or []).df()


def _clean_value(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return None if not np.isfinite(f) else f
    if isinstance(v, (str, bytes)):
        return v
    try:
        return None if bool(pd.isna(v)) else v
    except (TypeError, ValueError):
        return v


def records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """NaN / Inf / NaT -> None，避免非法 JSON，且不构造整表 astype(object) 副本。"""
    if df.empty:
        return []
    cols = list(df.columns)
    col_vals: list[list[Any]] = []
    for c in cols:
        s = df[c]
        if pd.api.types.is_float_dtype(s.dtype):
            arr = s.to_numpy(dtype=float, copy=False)
            col_vals.append([None if not np.isfinite(v) else float(v) for v in arr])
        elif pd.api.types.is_bool_dtype(s.dtype):
            col_vals.append([None if pd.isna(v) else bool(v) for v in s.tolist()])
        elif pd.api.types.is_integer_dtype(s.dtype):
            col_vals.append([None if pd.isna(v) else int(v) for v in s.tolist()])
        else:
            col_vals.append([_clean_value(v) for v in s.tolist()])
    return [dict(zip(cols, row)) for row in zip(*col_vals)]


def table_exists(name: str) -> bool:
    spec = VIEW_SPECS.get(name)
    return bool(spec) and _glob(*spec) is not None


def upstream_glob_count() -> int:
    """只读校验用：当前可被视图消费的上游 parquet 文件数。"""
    n = 0
    for name, (layer, dataset) in VIEW_SPECS.items():
        base = layer_dir(layer) / dataset
        if base.exists():
            n += len(list(base.rglob("*.parquet")))
    return n


def data_root() -> Path:
    return PROJECT_ROOT / "data"
