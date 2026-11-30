"""三层数据湖读写封装（Raw / Normalized / Research）。

分层约定（总纲 3.3）::

    data/raw/         Layer 1  原始落盘：供应商原样字段 + source + fetched_at，禁止改写语义
    data/normalized/  Layer 2  统一编码：instrument_id、时间字段规范化、字段重命名
    data/research/    Layer 3  特征/模型/历史快照（P0 仅预留目录）

技术：Parquet（列存落盘）+ DuckDB（零拷贝查询）。写入用 PyArrow，读取默认走
DuckDB；若环境缺 duckdb 则自动降级为 pandas 读取并在日志中告警，保证 P0 脚本
在最小环境下仍可运行。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from ..core.config import get_settings
from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso

logger = get_logger(__name__)

LAYERS: tuple[str, ...] = ("raw", "normalized", "research", "findings")

try:  # pragma: no cover - 环境相关
    import duckdb

    DUCKDB_AVAILABLE = True
except Exception:  # pragma: no cover
    duckdb = None  # type: ignore[assignment]
    DUCKDB_AVAILABLE = False


def duckdb_available() -> bool:
    return DUCKDB_AVAILABLE


def layer_dir(layer: str) -> Path:
    if layer not in LAYERS:
        raise ValueError(f"unknown layer: {layer!r}, expected one of {LAYERS}")
    settings = get_settings()
    mapping = {
        "raw": settings.raw_dir,
        "normalized": settings.normalized_dir,
        "research": settings.research_dir,
        "findings": settings.findings_dir,
    }
    path = mapping[layer]
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_dataset(dataset: str) -> str:
    cleaned = str(dataset).strip().replace("\\", "/").strip("/")
    if not cleaned or ".." in cleaned.split("/"):
        raise ValueError(f"invalid dataset name: {dataset!r}")
    return cleaned


def parquet_path(layer: str, dataset: str) -> Path:
    base = layer_dir(layer) / _safe_dataset(dataset)
    if base.suffix == ".parquet":
        return base
    return base.with_suffix(".parquet")


def write_parquet(
    df: pd.DataFrame,
    layer: str,
    dataset: str,
    *,
    source: str,
    fetched_at: str | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> Path:
    """落盘 Parquet 并写入 sidecar 元数据。

    强制补齐 ``source`` / ``fetched_at`` 两列（时间规范红线），已有则不覆盖。
    """
    if not isinstance(df, pd.DataFrame):
        df = pd.DataFrame(df)

    out = df.copy()
    if "source" not in out.columns:
        out["source"] = source
    if "fetched_at" not in out.columns:
        out["fetched_at"] = fetched_at or now_utc_iso()

    target = parquet_path(layer, dataset)
    target.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(target, index=False, engine="pyarrow", compression="snappy")

    manifest = {
        "dataset": _safe_dataset(dataset),
        "layer": layer,
        "path": str(target),
        "rows": int(len(out)),
        "columns": [str(c) for c in out.columns],
        "source": source,
        "fetched_at": fetched_at or now_utc_iso(),
        "written_at": now_utc_iso(),
    }
    if extra_meta:
        manifest.update(extra_meta)
    target.with_suffix(".meta.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return target


def read_parquet(layer: str, dataset: str) -> pd.DataFrame:
    path = parquet_path(layer, dataset)
    if not path.exists():
        raise FileNotFoundError(path)
    if DUCKDB_AVAILABLE:
        con = duckdb.connect()
        try:
            return con.execute(f"SELECT * FROM read_parquet('{path.as_posix()}')").df()
        finally:
            con.close()
    return pd.read_parquet(path)


def query_sql(sql: str, layer: str | None = None) -> pd.DataFrame:
    """在数据湖上执行 SQL。

    ``{lake}`` 占位符会被替换为当前层目录（可配合 read_parquet glob 使用）。
    """
    if "read_parquet" not in sql.lower() and "{lake}" not in sql:
        raise ValueError("query_sql 只允许查询 Parquet 数据湖，请显式使用 read_parquet()")
    if "{lake}" in sql:
        base = layer_dir(layer or "raw")
        sql = sql.replace("{lake}", base.as_posix())
    if DUCKDB_AVAILABLE:
        con = duckdb.connect()
        try:
            return con.execute(sql).df()
        finally:
            con.close()
    raise RuntimeError("当前环境未安装 duckdb，无法执行数据湖 SQL 查询")


def write_jsonl(records: Iterable[dict[str, Any]], path: Path, *, append: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return path


# --------------------------------------------------------------- 年分区读写
def year_partition_path(layer: str, dataset: str, year: int) -> Path:
    return layer_dir(layer) / _safe_dataset(dataset) / f"year={year}" / "data.parquet"


def _replace_with_retry(src: Path, dst: Path, retries: int = 12) -> None:
    """Windows 上文件被读者占用时 os.replace 会报 WinError 5，重试即可。"""
    import time as _time

    last: Exception | None = None
    for attempt in range(retries):
        try:
            src.replace(dst)
            return
        except PermissionError as exc:  # 目标被其它进程（如报告脚本）读取
            last = exc
            _time.sleep(0.2 * (attempt + 1))
    raise PermissionError(f"无法替换 {dst}（被占用）: {last}")


def replace_year_partition(
    df: pd.DataFrame,
    layer: str,
    dataset: str,
    *,
    pk: tuple[str, ...],
    year_col: str = "year",
    source: str,
    drop_stale_years: bool = False,
) -> Path:
    """整分区替换：本次产出的年份分区**整体覆盖**，不读旧内容、不合并。

    与 ``upsert_year_partition`` 的区别在于**会不会留下幽灵行**。
    upsert 只按主键覆盖，若本次运行产出的主键集合比上次小（例如规则收紧、
    某组不再输出），旧键会永久留在分区里——表面行数对、内容却是过期的。

    因此凡是「表的全部内容都由本次运行决定」的结果表（诊断矩阵、回测汇总、
    换手诊断这类小表），一律用本函数；时间序列类数据仍用 upsert。

    .. note::
       旧实现是「先 ``unlink`` 目标文件，再调 upsert」，删除与写入之间留下窗口：
       并发读会撞上文件不存在（503），Windows 上删除失败还会静默降级成 upsert，
       把新旧日期混存。现在改为「写 .tmp → ``os.replace``」，单文件替换原子完成。

    ``drop_stale_years=True`` 用于**单日快照表**：跨年后 2027 分区出现、2026 分区
    若不清掉，查询端（未限 trade_date 时）会把两期榜单叠加成双倍行数。
    """
    if df.empty:
        raise ValueError("empty dataframe")
    if year_col not in df.columns:
        raise ValueError(f"missing year column: {year_col}")

    written: list[Path] = []
    years = sorted(int(y) for y in df[year_col].unique())

    for year in years:
        chunk = df[df[year_col].astype(int) == year]
        target = year_partition_path(layer, dataset, year)
        target.parent.mkdir(parents=True, exist_ok=True)
        sort_cols = [c for c in pk if c in chunk.columns]
        out = chunk.sort_values(sort_cols).reset_index(drop=True) if sort_cols else chunk
        tmp = target.with_suffix(".parquet.tmp")
        out.to_parquet(tmp, index=False, engine="pyarrow", compression="snappy")
        _replace_with_retry(tmp, target)
        written.append(target)

        manifest = {
            "dataset": _safe_dataset(dataset),
            "layer": layer,
            "year": year,
            "path": str(target),
            "rows": int(len(out)),
            "pk": list(pk),
            "source": source,
            "updated_at": now_utc_iso(),
        }
        target.with_suffix(".meta.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    if drop_stale_years and written:
        base = written[0].parent.parent
        for stale in sorted(base.glob("year=*")):
            try:
                stale_year = int(stale.name.split("=", 1)[1])
            except (IndexError, ValueError):
                continue
            if stale_year in years:
                continue
            for path in sorted(stale.rglob("*"), reverse=True):
                try:
                    path.unlink() if path.is_file() else path.rmdir()
                except (PermissionError, OSError):
                    logger.warning("stale year partition not removed: %s", path)
            try:
                stale.rmdir()
            except OSError:
                pass

    return written[-1]


def upsert_year_partition(
    df: pd.DataFrame,
    layer: str,
    dataset: str,
    *,
    pk: tuple[str, ...],
    year_col: str = "year",
    source: str,
) -> Path:
    """把一批数据合并进「年分区」，按主键覆盖，保证重跑幂等。

    * 分区键固定为 ``year=`` 目录，避免每天生成一个小文件；
    * 若分区已存在，读出后 concat + 按主键去重（保留新值）+ 排序再整体重写；
    * 写入使用临时文件 + 原子替换，避免中断留下半个 Parquet。
    """
    if df.empty:
        raise ValueError("empty dataframe")
    if year_col not in df.columns:
        raise ValueError(f"missing year column: {year_col}")
    missing = [c for c in pk if c not in df.columns]
    if missing:
        raise ValueError(f"missing pk columns: {missing}")

    written: list[Path] = []
    for year, chunk in df.groupby(year_col, sort=True):
        target = year_partition_path(layer, dataset, int(year))
        target.parent.mkdir(parents=True, exist_ok=True)
        merged = chunk.copy()
        if target.exists():
            existing = pd.read_parquet(target)
            merged = pd.concat([existing, merged], ignore_index=True)
        merged = merged.drop_duplicates(subset=list(pk), keep="last")
        sort_cols = [c for c in pk if c in merged.columns]
        if sort_cols:
            merged = merged.sort_values(sort_cols).reset_index(drop=True)

        tmp = target.with_suffix(".parquet.tmp")
        merged.to_parquet(tmp, index=False, engine="pyarrow", compression="snappy")
        _replace_with_retry(tmp, target)
        written.append(target)

        manifest = {
            "dataset": _safe_dataset(dataset),
            "layer": layer,
            "year": int(year),
            "path": str(target),
            "rows": int(len(merged)),
            "pk": list(pk),
            "source": source,
            "updated_at": now_utc_iso(),
        }
        target.with_suffix(".meta.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return written[-1]


def read_dataset(
    dataset: str,
    layer: str = "normalized",
    *,
    start: str | None = None,
    end: str | None = None,
    date_col: str | None = None,
) -> pd.DataFrame:
    """读取整个数据集的年分区；可用日期列裁剪。"""
    base = layer_dir(layer) / _safe_dataset(dataset)
    files = sorted(base.rglob("*.parquet"))
    if not files:
        return pd.DataFrame()
    glob = (base / "**" / "*.parquet").as_posix()
    if DUCKDB_AVAILABLE:
        con = duckdb.connect()
        try:
            sql = f"SELECT * FROM read_parquet('{glob}', union_by_name=true)"
            if start and end and date_col:
                sql += f" WHERE {date_col} >= '{start}' AND {date_col} <= '{end}'"
            return con.execute(sql).df()
        finally:
            con.close()
    frames = [pd.read_parquet(path) for path in files]
    df = pd.concat(frames, ignore_index=True)
    if start and end and date_col and date_col in df.columns:
        df = df[(df[date_col] >= start) & (df[date_col] <= end)]
    return df


def dataset_stats(dataset: str, layer: str = "normalized", date_col: str | None = None) -> dict[str, Any]:
    """数据集规模统计（行数 / 年份 / 首末日期），供验收报告使用。"""
    base = layer_dir(layer) / _safe_dataset(dataset)
    files = sorted(base.rglob("*.parquet"))
    if not files:
        return {"dataset": dataset, "layer": layer, "rows": 0, "years": [], "first_date": "unknown",
                "last_date": "unknown", "bytes": 0, "files": 0}
    rows = 0
    for path in files:
        rows += _parquet_rows(path)
    first, last = "unknown", "unknown"
    if date_col:
        glob = (base / "**" / "*.parquet").as_posix()
        if DUCKDB_AVAILABLE:
            con = duckdb.connect()
            try:
                row = con.execute(
                    f"SELECT min({date_col}) AS lo, max({date_col}) AS hi FROM read_parquet('{glob}')"
                ).fetchone()
                first, last = str(row[0]), str(row[1])
            finally:
                con.close()
    return {
        "dataset": dataset,
        "layer": layer,
        "rows": rows,
        "years": sorted({int(part.split("=")[1]) for p in files for part in p.parts if part.startswith("year=")}),
        "first_date": first,
        "last_date": last,
        "bytes": sum(p.stat().st_size for p in files),
        "files": len(files),
    }


def _parquet_rows(path: Path) -> int:
    import pyarrow.parquet as pq

    return int(pq.ParquetFile(path).metadata.num_rows)


def upsert_dimension(
    df: pd.DataFrame, layer: str, dataset: str, *, pk: tuple[str, ...], source: str
) -> Path:
    """维度表（无时间分区）整表合并写。"""
    if df.empty:
        raise ValueError("empty dataframe")
    target = layer_dir(layer) / _safe_dataset(dataset) / "data.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    merged = df.copy()
    if target.exists():
        merged = pd.concat([pd.read_parquet(target), merged], ignore_index=True)
    merged = merged.drop_duplicates(subset=list(pk), keep="last")
    tmp = target.with_suffix(".parquet.tmp")
    merged.to_parquet(tmp, index=False, engine="pyarrow", compression="snappy")
    _replace_with_retry(tmp, target)
    target.with_suffix(".meta.json").write_text(
        json.dumps(
            {
                "dataset": _safe_dataset(dataset),
                "layer": layer,
                "path": str(target),
                "rows": int(len(merged)),
                "pk": list(pk),
                "source": source,
                "updated_at": now_utc_iso(),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return target


def read_dimension(dataset: str, layer: str = "normalized") -> pd.DataFrame:
    path = layer_dir(layer) / _safe_dataset(dataset) / "data.parquet"
    if not path.exists():
        return pd.DataFrame()
    return pd.read_parquet(path)


def write_raw_shard(df: pd.DataFrame, dataset: str, *, shard: str) -> Path:
    """Layer 1 原始数据按「键」直写分片，不做读改写。

    为什么 raw 层不做年分区合并：raw 是供应商原样数据，按天/按期各存一份既能
    保留「每次抓取的原貌」，又避免了每抓一天就重写整年文件（O(n²) I/O）。
    读取端用递归 glob 统一处理两种布局。
    """
    if df.empty:
        raise ValueError("empty dataframe")
    year = "unknown"
    if "year" in df.columns:
        try:
            year = str(int(df["year"].iloc[0]))
        except (TypeError, ValueError):
            year = "unknown"
    target = layer_dir("raw") / _safe_dataset(dataset) / f"year={year}" / f"part-{_safe_shard(shard)}.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(target, index=False, engine="pyarrow", compression="snappy")
    return target


def _safe_shard(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(value))[:64]


def prune_after(
    dataset: str, layer: str, date_col: str, end: str | None, extra_filter: dict[str, str] | None = None
) -> int:
    """删除 ``date_col > end`` 的行（时间序列上限收敛后的清理）。

    为什么需要：研究层是「按年分区 + 主键合并写」。当上限从 A 收敛到 B（A > B）时，
    旧分区里 A 那天及之后的行不会被新数据覆盖，会留下「上限之外」的脏行。此函数在每次
    重算后把越界行清掉，保证「落盘内容 = 本次重算结果」。
    """
    if not end:
        return 0
    base = layer_dir(layer) / _safe_dataset(dataset)
    files = sorted(base.rglob("*.parquet"))
    removed = 0
    for path in files:
        frame = pd.read_parquet(path)
        if date_col not in frame.columns or frame.empty:
            continue
        mask = frame[date_col].astype(str) > str(end)
        if extra_filter:
            for col, value in extra_filter.items():
                if col in frame.columns:
                    mask &= frame[col].astype(str) == str(value)
        if not mask.any():
            continue
        kept = frame[~mask]
        removed += int(mask.sum())
        tmp = path.with_suffix(".parquet.tmp")
        kept.to_parquet(tmp, index=False, engine="pyarrow", compression="snappy")
        _replace_with_retry(tmp, path)
    return removed
