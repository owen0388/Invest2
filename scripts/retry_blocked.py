"""重试所有处于 blocked / failed / empty 的同步键。

为什么需要它：门禁拦截（blocked）与瞬时失败（failed）都不会被普通运行再处理
（普通运行只跳过 status=ok），必须显式重试。empty 表示该交易日数据尚未发布，
每次运行都会自动重试，这里一并覆盖。

用法::

    python scripts/retry_blocked.py                 # 全部数据集
    python scripts/retry_blocked.py --dataset etf_nav
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.db.sqlite import session_scope  # noqa: E402
from app.sync.engine import SyncEngine  # noqa: E402


def pending_keys(dataset: str) -> list[str]:
    from sqlalchemy import text

    with session_scope() as session:
        rows = session.execute(
            text(
                "SELECT key FROM sync_state WHERE dataset=:d AND status IN ('blocked','failed') ORDER BY key"
            ),
            {"d": dataset},
        ).all()
    return [str(r[0]) for r in rows]


def main() -> int:
    parser = argparse.ArgumentParser(description="重试被拦截/失败的同步键")
    parser.add_argument("--dataset", default=None, help="只处理某个数据集")
    args = parser.parse_args()

    settings = bootstrap()
    engine = SyncEngine(settings=settings)
    with session_scope() as session:
        from sqlalchemy import text

        datasets = [
            str(r[0])
            for r in session.execute(
                text(
                    "SELECT DISTINCT dataset FROM sync_state WHERE status IN ('blocked','failed') ORDER BY dataset"
                )
            ).all()
        ]
    if args.dataset:
        datasets = [d for d in datasets if d == args.dataset]

    total = 0
    for dataset in datasets:
        keys = pending_keys(dataset)
        if not keys:
            continue
        print(f"[retry] {dataset}: {len(keys)} 个待重试键")
        summary = engine.run(dataset, keys[0], keys[-1], force=True, keys=keys)
        total += summary.keys_done
        print(
            f"        -> {summary.status} done={summary.keys_done} blocked={summary.keys_blocked} "
            f"failed={summary.keys_failed} rows={summary.rows_raw}"
        )
    print(f"[retry] 合计重试成功 {total} 个键")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
