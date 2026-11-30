"""P1 增量同步入口：交易日历驱动、可断点续跑、可单日重跑。

用法::

    # 参考数据（必须先跑，日历/身份/分类是其它数据集的前置）
    python scripts/sync_history.py --dataset trade_cal,stock_basic,sw_classify,sw_member_raw

    # 行情类全量回补（可分批，达到 --budget 次调用即停，下次接着跑）
    python scripts/sync_history.py --dataset stock_daily --budget 3500

    # 单日重跑（幂等验证）
    python scripts/sync_history.py --dataset stock_daily --date 2024-06-03 --force

    # 查看进度
    python scripts/sync_history.py --status
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from datetime import date  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.sqlite import init_db, session_scope  # noqa: E402
from app.db.lake import read_dataset  # noqa: E402
from app.db.sqlite import session_scope as db_session  # noqa: E402
from app.sync.datasets import DATASETS  # noqa: E402
from app.sync.engine import SyncEngine  # noqa: E402

# 时间窗红线：行情类最早 2019-06-01，财务最早 2018-01-01，绝不允许更早
QUOTE_MIN_START = "2019-06-01"
FIN_MIN_START = "2018-01-01"
RESEARCH_START = "2020-01-01"

FIN_DATASETS = {
    "fin_income",
    "fin_balancesheet",
    "fin_cashflow",
    "fin_indicator",
    "fin_forecast",
    "fin_express",
    "fin_mainbz",
}
REFERENCE_ORDER = ["trade_cal", "stock_basic", "sw_classify", "sw_member_raw"]
BULK_ORDER = [
    "stock_daily",
    "stock_adj_factor",
    "stock_daily_basic",
    "stock_limit",
    "stock_suspend",
    "stock_namechange",
    "moneyflow",
    "margin_detail",
    "hk_hold",
    "sw_daily",
    "csi_industry_weight",
    "etf_daily",
    "etf_nav",
    "etf_adj_factor",
    "etf_share",
    "etf_portfolio",
    "fin_income",
    "fin_balancesheet",
    "fin_cashflow",
    "fin_indicator",
    "fin_forecast",
    "fin_express",
    "fin_mainbz",
]


def default_start(dataset: str) -> str:
    return FIN_MIN_START if dataset in FIN_DATASETS else QUOTE_MIN_START


def resolve_datasets(raw: str) -> list[str]:
    if raw.strip() == "all":
        return REFERENCE_ORDER + BULK_ORDER
    names = [n.strip() for n in raw.split(",") if n.strip()]
    unknown = [n for n in names if n not in DATASETS]
    if unknown:
        raise SystemExit(f"未知数据集：{unknown}\n可用：{', '.join(DATASETS)}")
    return names


def repair_gaps(engine: SyncEngine, dataset: str, start: str, end: str) -> int:
    """把「状态=ok 但数据实际缺失」的键重置为待同步。

    进程被中断时，缓冲区里的数据可能没落盘，而旧版本曾提前标记 ok —— 这会造成
    永久空洞。修复逻辑用「数据实际存在与否」反查状态，而不是相信状态表。
    """
    spec = DATASETS[dataset]
    keys = engine.keys_for(spec, start, end)
    if spec.granularity == "trade_date":
        df = read_dataset(dataset, "normalized", start=start, end=end, date_col=spec.date_col)
        present = set(df[spec.date_col].dropna().astype(str)) if not df.empty else set()
        missing = [k for k in keys if k not in present]
    elif spec.granularity == "period":
        from app.sync.datasets import compact

        df = read_dataset(dataset, "normalized", date_col=spec.date_col)
        present = set(df[spec.date_col].dropna().astype(str).str.replace("-", "")) if not df.empty else set()
        missing = [k for k in keys if compact(k) not in present]
    elif spec.granularity == "ts_code":
        df = read_dataset(dataset, "normalized", date_col=spec.date_col)
        present = set(df["ts_code"].dropna().astype(str)) if not df.empty else set()
        missing = [k for k in keys if k not in present]
    else:
        return 0
    if not missing:
        return 0
    with db_session() as session:
        from sqlalchemy import text

        session.execute(
            text("DELETE FROM sync_state WHERE dataset=:d AND key IN :keys").bindparams(
                __import__("sqlalchemy").bindparam("keys", expanding=True)
            ),
            {"d": dataset, "keys": missing},
        )
    print(f"    [repair] {dataset}: 发现 {len(missing)} 个空洞键，已重置待补（示例 {missing[:3]}）")
    from app.core.config import get_settings

    journal = get_settings().raw_dir / "p1_repairs.json"
    payload = []
    if journal.exists():
        try:
            payload = json.loads(journal.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = []
    payload.append(
        {
            "dataset": dataset,
            "missing_keys": len(missing),
            "examples": missing[:5],
            "start": start,
            "end": end,
            "repaired_at": now_utc_iso(),
        }
    )
    journal.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(missing)


def print_status() -> int:
    with session_scope() as session:
        rows = session.execute(
            __import__("sqlalchemy").text(
                "SELECT dataset, status, COUNT(*) AS n, SUM(rows) AS rows FROM sync_state "
                "GROUP BY dataset, status ORDER BY dataset, status"
            )
        ).all()
    if not rows:
        print("[status] 尚无同步记录")
        return 0
    current = None
    for dataset, status, count, total in rows:
        if dataset != current:
            print(f"\n{dataset}")
            current = dataset
        print(f"   {status:<8} keys={count:<6} rows={total or 0}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="P1 增量同步")
    parser.add_argument("--dataset", default="all", help="数据集名，逗号分隔，或 all")
    parser.add_argument("--start", default=None, help="开始日期 YYYY-MM-DD（默认按数据集类型取红线起点）")
    parser.add_argument("--end", default=None, help="结束日期 YYYY-MM-DD（默认今天）")
    parser.add_argument("--date", default=None, help="只同步某一天（单日重跑）")
    parser.add_argument("--budget", type=int, default=1_000_000, help="本次最多调用次数（用于分批）")
    parser.add_argument("--force", action="store_true", help="忽略已完成状态，强制重跑")
    parser.add_argument("--status", action="store_true", help="只打印同步进度")
    parser.add_argument("--repair", action="store_true", help="同步前先反查数据缺失的键并重置状态")
    parser.add_argument("--rate-limit", type=int, default=None, help="每分钟请求上限（默认取 .env）")
    parser.add_argument("--workers", type=int, default=6, help="并发取数线程数（写库始终串行）")
    parser.add_argument("--out-dir", default=None, help="运行摘要输出目录")
    args = parser.parse_args()

    settings = bootstrap()
    init_db(settings.db_path)
    if args.status:
        return print_status()

    datasets = resolve_datasets(args.dataset)
    end = args.end or date.today().isoformat()
    out_dir = Path(args.out_dir) if args.out_dir else settings.raw_dir / "sync_runs"
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.rate_limit:
        settings.tushare_rate_limit_per_min = args.rate_limit

    engine = SyncEngine(settings=settings, progress=lambda msg: print(msg, flush=True), workers=args.workers)
    results: list[dict] = []
    started = time.monotonic()

    for dataset in datasets:
        spec = DATASETS[dataset]
        if spec.granularity == "dimension":
            start, end_ds = QUOTE_MIN_START, end
        elif args.date:
            start = end_ds = args.date
        else:
            start = args.start or default_start(dataset)
            if dataset in FIN_DATASETS and start < FIN_MIN_START:
                raise SystemExit(f"{dataset} 起点 {start} 早于财务红线 {FIN_MIN_START}")
            if dataset not in FIN_DATASETS and dataset not in REFERENCE_ORDER and start < QUOTE_MIN_START:
                raise SystemExit(f"{dataset} 起点 {start} 早于行情红线 {QUOTE_MIN_START}")
            end_ds = end

        print(f"\n==> {dataset}  [{start} ~ {end_ds}]  {spec.description}")
        if args.repair:
            repair_gaps(engine, dataset, start, end_ds)
        summary = engine.run(dataset, start, end_ds, budget=args.budget, force=args.force)
        payload = summary.to_dict() | {
            "start": start,
            "end": end_ds,
            "generated_at": now_utc_iso(),
            "budget": args.budget,
            "force": args.force,
        }
        results.append(payload)
        print(
            f"    -> {summary.status}  done={summary.keys_done} skipped={summary.keys_skipped} "
            f"failed={summary.keys_failed} blocked={summary.keys_blocked} empty={summary.keys_empty} rows={summary.rows_raw} "
            f"calls={summary.calls} {summary.elapsed_s:.1f}s"
        )
        if summary.gate_blocks:
            for block in summary.gate_blocks[:3]:
                print(f"    !! 门禁拦截 {block['key']}: {block['detail'][:120]}")
        if summary.errors:
            for err in summary.errors[:3]:
                print(f"    !! {err}")

    out_path = out_dir / f"sync_{now_utc_iso().replace(':', '').replace('-', '')}.json"
    out_path.write_text(
        json.dumps(
            {"generated_at": now_utc_iso(), "elapsed_s": round(time.monotonic() - started, 1), "runs": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n[summary] {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
