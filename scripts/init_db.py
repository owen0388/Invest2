"""初始化 SQLite 元数据库（幂等）。

用法::

    python scripts/init_db.py
    python scripts/init_db.py --db data/meta.db --verbose
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.db.sqlite import init_db, table_counts  # noqa: E402

EXPECTED_TABLES = (
    "instrument_master",
    "instrument_aliases",
    "instrument_history",
    "instrument_provider_mapping",
    "news_articles",
    "ingestion_runs",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="初始化 Invest 2.0 SQLite 元数据库")
    parser.add_argument("--db", default=None, help="自定义 meta.db 路径（默认取 .env 的 DATA_DIR）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args()

    settings = bootstrap()
    db_path = Path(args.db).resolve() if args.db else settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)

    tables = init_db(db_path)
    counts = table_counts(db_path)

    missing = [t for t in EXPECTED_TABLES if t not in tables]
    payload = {
        "status": "ok" if not missing else "missing_tables",
        "db_path": str(db_path),
        "tables": tables,
        "counts": counts,
        "missing": missing,
        "data_dir": str(settings.data_dir),
        "layers": {
            "raw": str(settings.raw_dir),
            "normalized": str(settings.normalized_dir),
            "research": str(settings.research_dir),
        },
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[init_db] db       : {db_path}")
        print(f"[init_db] 数据湖   : {settings.data_dir}")
        print(f"[init_db] 建表结果 : {len(tables)} 张 -> {', '.join(tables)}")
        for name in EXPECTED_TABLES:
            print(f"           - {name:<32} rows={counts.get(name, 0)}")
        print(f"[init_db] 状态     : {payload['status']}")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
