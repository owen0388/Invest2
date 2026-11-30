"""P1 增量同步引擎：交易日历驱动、幂等、断点续跑、质量门禁。

一次 ``run()`` 做四件事：

1. 依据数据集粒度把 [start, end] 展开成一组「键」（交易日 / 报告期 / 标的 / 年份）；
2. 跳过 ``sync_state`` 中已成功且本次未 ``force`` 的键（断点续跑）；
3. 取数 → 标准化 → 质量门禁 → 合并写入 Layer 1(raw) 与 Layer 2(normalized)；
4. 全部留痕：``sync_state``、``quality_gate_results``、``ingestion_runs``、``dataset_manifest``。

两个工程约束：

* **取数并发、写库串行**：多线程只做 HTTP 与 DataFrame 解析，写库动作全部回到主线程，
  避免同一 Parquet 年分区被并发读改写坏；
* **每键一个短事务**：写锁只持有毫秒级，即使多个进程同时回补不同数据集也不会互相
  锁死（长时间持锁是 SQLite "database is locked" 的根因）。

幂等的关键：写入走「年分区 + 主键去重」，同一交易日重跑只会覆盖同一批主键。
"""

from __future__ import annotations

import json
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import (
    dataset_stats,
    read_dataset,
    read_dimension,
    upsert_dimension,
    upsert_year_partition,
    write_raw_shard,
)
from ..db.models import DatasetManifest, IngestionRun, InstrumentMaster, QualityGateResult, SyncState
from ..db.sqlite import session_scope
from ..providers.tushare_client import TushareClient
from .datasets import (
    CSI_INDUSTRY_CANDIDATES,
    CSI_SUB_INDUSTRY,
    DATASETS,
    INDEX_DAILY_CODES,
    SW_L1_CODES,
    DatasetDef,
    SyncContext,
    quarter_periods,
    year_keys,
)
from .quality import GateOutcome, run_gates

logger = get_logger(__name__)

SYNC_SOURCE = "tushare"


@dataclass
class RunSummary:
    run_id: str
    dataset: str
    keys_total: int = 0
    keys_done: int = 0
    keys_skipped: int = 0
    keys_failed: int = 0
    keys_blocked: int = 0
    keys_empty: int = 0
    rows_raw: int = 0
    calls: int = 0
    dedup_dropped: int = 0
    elapsed_s: float = 0.0
    status: str = "ok"
    errors: list[str] = field(default_factory=list)
    gate_blocks: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "dataset": self.dataset,
            "keys_total": self.keys_total,
            "keys_done": self.keys_done,
            "keys_skipped": self.keys_skipped,
            "keys_failed": self.keys_failed,
            "keys_blocked": self.keys_blocked,
            "keys_empty": self.keys_empty,
            "rows_raw": self.rows_raw,
            "calls": self.calls,
            "dedup_dropped": self.dedup_dropped,
            "elapsed_s": round(self.elapsed_s, 2),
            "status": self.status,
            "errors": self.errors[:10],
            "gate_blocks": self.gate_blocks[:10],
        }


class SyncEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: TushareClient | None = None,
        db_path: Any = None,
        progress: Callable[[str], None] | None = None,
        flush_rows: int = 60_000,
        workers: int = 1,
    ):
        self.settings = settings or get_settings()
        self.client = client or TushareClient(settings=self.settings)
        self.db_path = db_path or self.settings.db_path
        self.progress = progress or (lambda msg: None)
        self.flush_rows = flush_rows
        self.workers = max(1, int(workers))
        self._instrument_map: dict[str, str] | None = None
        self._calendar: list[str] | None = None
        self._pending_marks: list[tuple[str, int, str | None]] = []
        self._current_dataset: str = ""
        self._run_start: str | None = None
        self._run_end: str | None = None

    # ------------------------------------------------------------------ 上下文
    @property
    def instrument_map(self) -> dict[str, str]:
        if self._instrument_map is None:
            mapping: dict[str, str] = {}
            try:
                with session_scope(self.db_path) as session:
                    rows = session.execute(
                        select(InstrumentMaster.provider_code, InstrumentMaster.instrument_id)
                    ).all()
                mapping = {str(code): str(iid) for code, iid in rows if code}
            except Exception as exc:  # noqa: BLE001
                logger.warning("instrument map load failed: %s", exc)
            self._instrument_map = mapping
        return self._instrument_map

    def context(self, source: str) -> SyncContext:
        return SyncContext(
            client=self.client,
            instrument_map=self.instrument_map,
            fetched_at=now_utc_iso(),
            source=source,
            fallback_ids={},
            start_date=self._run_start,
            end_date=self._run_end,
        )

    # -------------------------------------------------------------------- 日历
    def calendar(self) -> list[str]:
        if self._calendar is None:
            df = read_dataset("trade_cal", "normalized", date_col="cal_date")
            if df.empty:
                self._calendar = []
            else:
                opened = df[df["is_open"].astype(int) == 1]
                self._calendar = sorted(set(opened["cal_date"].dropna().astype(str).tolist()))
        return self._calendar

    def keys_for(self, spec: DatasetDef, start: str, end: str) -> list[str]:
        if spec.granularity == "trade_date":
            cal = [d for d in self.calendar() if start <= d <= end]
            if not cal:
                raise RuntimeError("交易日历为空：请先同步 trade_cal 数据集")
            return cal
        if spec.granularity == "period":
            lo, hi = spec.fetch_range or (start, end)
            return quarter_periods(max(lo, start), min(hi, end))
        if spec.granularity == "range":
            lo, hi = spec.fetch_range or (start, end)
            return year_keys(max(lo, start), min(hi, end))
        if spec.granularity == "dimension":
            return {
                "stock_basic": ["L", "D", "P"],
                "sw_classify": ["L1", "L2", "L3"],
                "sw_member_raw": ["current"],
            }.get(spec.name, ["all"])
        if spec.granularity == "ts_code":
            if spec.name == "sw_daily":
                # L1 + L2 一起取：P4 起申万二级（约 134 个）作为全市场细分参照
                from ..db.lake import read_dimension

                classify = read_dimension("sw_classify")
                codes = (
                    classify.loc[classify["level"].astype(str).isin(["L1", "L2"]), "index_code"]
                    .dropna()
                    .astype(str)
                    .unique()
                    .tolist()
                    if not classify.empty
                    else []
                )
                return codes or list(SW_L1_CODES)
            if spec.name == "csi_industry_weight":
                return list(CSI_INDUSTRY_CANDIDATES) + list(CSI_SUB_INDUSTRY)
            if spec.name == "index_daily":
                return list(INDEX_DAILY_CODES)
            if spec.name == "etf_share":
                return self._etf_codes()
            return []
        raise ValueError(f"unknown granularity: {spec.granularity}")

    def _etf_codes(self) -> list[str]:
        with session_scope(self.db_path) as session:
            rows = session.execute(
                select(InstrumentMaster.provider_code).where(InstrumentMaster.instrument_type == "etf")
            ).scalars().all()
        codes = [str(code) for code in rows if code]
        return sorted({c for c in codes if c.rsplit(".", 1)[-1] in ("SH", "SZ", "BJ")})

    # -------------------------------------------------------------------- 同步
    def run(
        self,
        dataset: str,
        start: str,
        end: str,
        *,
        budget: int = 1_000_000,
        force: bool = False,
        progress_every: int = 50,
        keys: list[str] | None = None,
    ) -> RunSummary:
        spec = DATASETS[dataset]
        self._current_dataset = dataset
        run_id = uuid.uuid4().hex[:16]
        summary = RunSummary(run_id=run_id, dataset=dataset)
        started = time.monotonic()
        keys = keys if keys is not None else self.keys_for(spec, start, end)
        summary.keys_total = len(keys)

        state = self._load_state(dataset)
        self._start_run_record(run_id, dataset, start, end, force)
        pending = [k for k in keys if force or state.get(k) != "ok"]
        summary.keys_skipped = len(keys) - len(pending)
        buffers: dict[int, list[pd.DataFrame]] = {}
        self._pending_marks: list[tuple[str, int]] = []
        self._run_start = start
        self._run_end = end
        calls_at_start = self.client.request_count

        try:
            if self.workers > 1 and spec.granularity in ("trade_date", "period", "ts_code"):
                self._run_concurrent(spec, pending, summary, buffers, budget, calls_at_start, progress_every)
            else:
                self._run_serial(spec, pending, summary, buffers, budget, calls_at_start, progress_every)

            self._flush(spec, buffers)
            self._commit_marks()
            summary.calls = self.client.request_count - calls_at_start
            summary.status = self._final_status(summary)
            self._finalize(run_id, spec, summary)
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.errors.append(f"{type(exc).__name__}: {exc}")
            logger.exception("sync %s failed", dataset)
            self._record_run_failure(run_id, summary, exc)
            raise
        finally:
            self._run_start = None
            self._run_end = None
            summary.elapsed_s = time.monotonic() - started

        return summary

    # ---------------------------------------------------------------- 两种调度
    def _run_serial(self, spec, pending, summary, buffers, budget, calls_at_start, progress_every):
        for index, key in enumerate(pending, start=1):
            if self.client.request_count - calls_at_start >= budget:
                summary.status = "budget_exhausted"
                self.progress(f"[{spec.name}] 达到调用预算 {budget}，已处理 {index - 1}/{len(pending)}")
                return
            frames, meta = self._fetch_key(spec, key, summary)
            self._process(spec, key, frames, meta, summary, buffers)
            if index % progress_every == 0:
                self._progress_line(spec.name, index, len(pending), summary)

    def _run_concurrent(self, spec, pending, summary, buffers, budget, calls_at_start, progress_every):
        _ = self.instrument_map  # 预热，避免多线程重复查库
        inflight: dict[Any, str] = {}
        iterator = iter(pending)
        processed = 0
        exhausted = False

        def submit_next(pool: ThreadPoolExecutor) -> bool:
            nonlocal exhausted
            if exhausted:
                return False
            if self.client.request_count - calls_at_start >= budget:
                exhausted = True
                return False
            try:
                key = next(iterator)
            except StopIteration:
                return False
            inflight[pool.submit(self._fetch_key_threadsafe, spec, key)] = key
            return True

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            for _ in range(self.workers * 2):
                submit_next(pool)
            while inflight:
                done, _ = wait(list(inflight.keys()), return_when=FIRST_COMPLETED)
                for future in done:
                    key = inflight.pop(future)
                    frames, meta, errors = future.result()
                    summary.errors.extend(errors)
                    self._process(spec, key, frames, meta, summary, buffers)
                    processed += 1
                    if processed % progress_every == 0:
                        self._progress_line(spec.name, processed, len(pending), summary)
                    submit_next(pool)
        if exhausted:
            summary.status = "budget_exhausted"
            self.progress(f"[{spec.name}] 达到调用预算 {budget}，已处理 {processed}/{len(pending)}")

    def _progress_line(self, dataset: str, index: int, total: int, summary: RunSummary) -> None:
        self.progress(
            f"[{dataset}] {index}/{total} 完成={summary.keys_done} 跳过={summary.keys_skipped} "
            f"失败={summary.keys_failed} 拦截={summary.keys_blocked} 空={summary.keys_empty} 行数={summary.rows_raw}"
        )

    # -------------------------------------------------------------------- 取数
    def _fetch_key_threadsafe(self, spec: DatasetDef, key: str):
        """线程内执行：不触碰数据库会话。"""
        local = RunSummary(run_id="-", dataset=spec.name)
        frames, meta = self._fetch_key(spec, key, local)
        return frames, meta, local.errors

    def _fetch_key(self, spec: DatasetDef, key: str, summary: RunSummary):
        ctx = self.context(f"tushare.{spec.name}")
        last_error = ""
        for attempt in range(1, 4):
            try:
                frames, meta = spec.fetch(ctx, key)
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(min(2 ** attempt, 10))
                continue
            status = meta.get("status")
            if status in ("rate_limited", "network_error") and attempt < 3:
                last_error = meta.get("msg", "")
                time.sleep(min(2 ** attempt, 10))
                continue
            return frames, meta
        summary.errors.append(f"{key}: retries exhausted {last_error[:80]}")
        return [], {"status": "failed", "rows": 0, "msg": last_error[:200]}

    # -------------------------------------------------------------------- 入库
    def _process(self, spec: DatasetDef, key: str, frames, meta, summary: RunSummary, buffers) -> None:
        """每个键一个独立短事务：写锁只持有毫秒级。"""
        with session_scope(self.db_path) as session:
            self._process_inner(session, spec, key, frames, meta, summary, buffers)

    def _process_inner(self, session, spec, key, frames, meta, summary, buffers) -> None:
        status = meta.get("status")
        if status not in ("ok", "partial"):
            summary.keys_failed += 1
            summary.errors.append(f"{key}: {status} {str(meta.get('msg', ''))[:60]}")
            self._mark(session, spec.name, key, "failed", 0, str(meta.get("msg", ""))[:200])
            return

        if not frames:
            if spec.granularity == "trade_date":
                # 当日数据尚未发布（或未来日期）：记为 empty，下次运行自动重试
                self._mark(session, spec.name, key, "empty", 0)
                summary.keys_empty += 1
            else:
                self._mark(session, spec.name, key, "ok", 0)
                summary.keys_done += 1
            return

        raw = pd.concat(frames, ignore_index=True)
        before = len(raw)
        pk_cols = [c for c in spec.pk if c in raw.columns]
        if pk_cols:
            raw = raw.drop_duplicates(subset=pk_cols, keep="last")
        summary.dedup_dropped += before - len(raw)

        gates = run_gates(
            spec,
            raw,
            history_rows=self._history_rows(session, spec.name, key),
            calendar=self.calendar(),
            expected_date=key if spec.granularity == "trade_date" else None,
        )
        self._record_gates(session, summary.run_id, spec.name, gates)
        failed = [g for g in gates if not g.ok]
        if failed:
            summary.keys_blocked += 1
            summary.gate_blocks.append(
                {"key": key, "gates": [f.name for f in failed], "detail": failed[0].detail[:200]}
            )
            self._mark(
                session, spec.name, key, "blocked", len(raw),
                "; ".join(f"{f.name}: {f.detail}" for f in failed)[:400],
            )
            return

        normalized = spec.normalize(
            raw,
            {
                "instrument_map": self.instrument_map,
                "fetched_at": now_utc_iso(),
                "fallback_ids": {},
                "source": f"tushare.{spec.name}",
            },
        )
        self._write_raw(spec, raw, normalized, key)
        summary.rows_raw += len(normalized)
        if not normalized.empty:
            for year, chunk in normalized.groupby("year"):
                buffers.setdefault(int(year), []).append(chunk)
        summary.keys_done += 1
        note = "truncated_at_offset_limit" if meta.get("truncated") else None
        # 关键：先落盘、后标记。写入是按批缓冲的，若此时就标记 ok，进程被中断会导致
        # 「状态已成功但数据缺失」的永久空洞（P1 首次回补即踩到该坑）。
        self._pending_marks.append((key, len(normalized), note))

        # 注意：必须按「行数」判断，而不是按 DataFrame 个数（后者永远达不到阈值，
        # 会导致整轮数据只在结尾落盘，一旦进程中断就全部丢失）。
        buffered = sum(len(frame) for frames in buffers.values() for frame in frames)
        if buffered >= self.flush_rows:
            self._flush(spec, buffers)
            self._commit_marks()

    def _commit_marks(self) -> None:
        """把「已确认落盘」的键标记为 ok（与数据写入同批，保证不出现状态/数据不一致）。"""
        if not self._pending_marks:
            return
        dataset = self._current_dataset
        with session_scope(self.db_path) as session:
            for key, rows, note in self._pending_marks:
                self._mark(session, dataset, key, "ok", rows, note)
        self._pending_marks = []

    def _flush(self, spec: DatasetDef, buffers: dict[int, list[pd.DataFrame]]) -> None:
        if not buffers:
            return
        for year, frames in list(buffers.items()):
            if not frames:
                continue
            merged = pd.concat(frames, ignore_index=True)
            if spec.granularity == "dimension":
                upsert_dimension(merged, "normalized", spec.name, pk=spec.pk, source=f"tushare.{spec.name}")
            else:
                upsert_year_partition(merged, "normalized", spec.name, pk=spec.pk, source=f"tushare.{spec.name}")
        buffers.clear()

    def _write_raw(self, spec: DatasetDef, raw: pd.DataFrame, normalized: pd.DataFrame, key: str) -> None:
        """Layer 1 按「键」直写分片：保留供应商原样字段，不做任何读改写。"""
        out = raw.copy()
        out["source"] = f"tushare.{spec.name}"
        out["fetched_at"] = normalized["fetched_at"].iloc[0] if not normalized.empty else now_utc_iso()
        if "year" in normalized.columns and len(normalized) == len(out):
            out["year"] = normalized["year"].values
        else:
            out["year"] = 0
        if spec.granularity == "dimension":
            upsert_dimension(
                out, "raw", spec.name, pk=tuple(c for c in spec.pk if c in out.columns),
                source=f"tushare.{spec.name}",
            )
        else:
            write_raw_shard(out, spec.name, shard=key)

    # ---------------------------------------------------------------- 状态维护
    def _start_run_record(self, run_id: str, dataset: str, start: str, end: str, force: bool) -> None:
        with session_scope(self.db_path) as session:
            session.add(
                IngestionRun(
                    run_id=run_id,
                    source=SYNC_SOURCE,
                    endpoint=dataset,
                    started_at=now_utc_iso(),
                    notes_json=json.dumps(
                        {"dataset": dataset, "start": start, "end": end, "force": force, "workers": self.workers},
                        ensure_ascii=False,
                    ),
                )
            )

    def _load_state(self, dataset: str) -> dict[str, str]:
        with session_scope(self.db_path) as session:
            rows = session.execute(
                select(SyncState.key, SyncState.status).where(SyncState.dataset == dataset)
            ).all()
        return {str(key): str(status) for key, status in rows}

    def _mark(self, session: Session, dataset: str, key: str, status: str, rows: int, error: str | None = None):
        obj = session.get(SyncState, (dataset, key))
        if obj is None:
            obj = SyncState(dataset=dataset, key=key)
            session.add(obj)
        obj.status = status
        obj.rows = int(rows or 0)
        obj.attempts = int(obj.attempts or 0) + 1
        obj.error = error
        obj.updated_at = now_utc_iso()

    def _record_gates(self, session: Session, run_id: str, dataset: str, gates: Iterable[GateOutcome]) -> None:
        for gate in gates:
            session.add(
                QualityGateResult(
                    run_id=run_id,
                    dataset=dataset,
                    gate=gate.name,
                    status="pass" if gate.ok else "fail",
                    detail=(gate.detail or "")[:1000],
                )
            )

    def _history_rows(self, session: Session, dataset: str, key: str) -> list[int]:
        rows = session.execute(
            select(SyncState.rows)
            .where(SyncState.dataset == dataset, SyncState.key < key, SyncState.status == "ok")
            .order_by(SyncState.key.desc())
            .limit(20)
        ).scalars().all()
        return [int(r) for r in rows if r is not None]

    def _final_status(self, summary: RunSummary) -> str:
        if summary.keys_failed and summary.keys_done == 0:
            return "failed"
        if summary.keys_failed or summary.keys_blocked:
            return "partial"
        return "ok"

    def _finalize(self, run_id: str, spec: DatasetDef, summary: RunSummary) -> None:
        with session_scope(self.db_path) as session:
            stats = dataset_stats(spec.name, "normalized", spec.date_col) if spec.granularity != "dimension" else {}
            manifest = session.get(DatasetManifest, spec.name)
            if manifest is None:
                manifest = DatasetManifest(dataset=spec.name)
                session.add(manifest)
            manifest.layer = "normalized"
            manifest.description = spec.description
            manifest.rows = int(stats.get("rows", 0))
            manifest.first_date = str(stats.get("first_date", "unknown"))
            manifest.last_date = str(stats.get("last_date", "unknown"))
            manifest.years_json = json.dumps(stats.get("years", []))
            manifest.bytes = int(stats.get("bytes", 0))
            manifest.updated_at = now_utc_iso()

            if spec.granularity == "trade_date" and manifest.first_date not in ("unknown", ""):
                session.add(self._calendar_gate(run_id, spec, manifest))

            run = session.get(IngestionRun, run_id)
            if run is not None:
                run.finished_at = now_utc_iso()
                run.duration_ms = int(summary.elapsed_s * 1000)
                run.request_count = summary.calls
                run.success_count = summary.keys_done
                run.failure_count = summary.keys_failed + summary.keys_blocked
                run.rows_written = summary.rows_raw
                run.circuit_state = "closed"
                run.error_type = summary.status if summary.status != "ok" else None
                run.error_message = "; ".join(summary.errors[:5]) or None

    def _calendar_gate(self, run_id: str, spec: DatasetDef, manifest: DatasetManifest) -> QualityGateResult:
        """数据集级「交易日连续性」门禁：逐日比对日历与实际落盘日期。"""
        from .quality import dataset_continuity

        df = read_dataset(spec.name, "normalized", date_col=spec.date_col)
        present = set(df[spec.date_col].dropna().astype(str)) if not df.empty else set()
        outcome = dataset_continuity(
            spec.name, self.calendar(), present, manifest.first_date, manifest.last_date
        )
        return QualityGateResult(
            run_id=run_id,
            dataset=spec.name,
            gate="calendar_gap",
            status="pass" if outcome.ok else "fail",
            detail=(outcome.detail or "")[:1000],
        )

    def _record_run_failure(self, run_id: str, summary: RunSummary, exc: Exception) -> None:
        try:
            with session_scope(self.db_path) as session:
                run = session.get(IngestionRun, run_id)
                if run is not None:
                    run.finished_at = now_utc_iso()
                    run.failure_count = summary.keys_failed + 1
                    run.error_type = type(exc).__name__
                    run.error_message = str(exc)[:500]
        except Exception:  # noqa: BLE001
            logger.warning("failed to record run failure", exc_info=True)


def dataset_frame(dataset: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """便捷读取标准化数据集（供报告与校验脚本使用）。"""
    spec = DATASETS[dataset]
    if spec.granularity == "dimension":
        return read_dimension(dataset)
    return read_dataset(dataset, "normalized", start=start, end=end, date_col=spec.date_col)
