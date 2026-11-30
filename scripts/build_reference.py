"""P1 参考数据加工入口：ST 区间、退市日期、申万成分快照、历史成员近似还原。

在行情与财务同步完成后运行（退市日期依赖 daily 最后交易日）：

    python scripts/build_reference.py
    python scripts/build_reference.py --snapshot-date 2026-11-24

产出 ``data/raw/p1_reference_result.json``，供验收报告直接引用。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.sqlite import init_db, session_scope  # noqa: E402
from app.sync.datasets import DATASETS  # noqa: E402
from app.sync.engine import SyncEngine  # noqa: E402
from app.sync.reference import (  # noqa: E402
    csi_weight_summary,
    rebuild_delist_info,
    rebuild_st_intervals,
    reconstruct_sw_membership,
    snapshot_sw_members,
)

SNAPSHOT_DATES = ("2020-01-02", "2022-06-30", "2024-01-02")


def main() -> int:
    parser = argparse.ArgumentParser(description="P1 参考数据加工")
    parser.add_argument("--snapshot-date", default=None, help="申万成分快照日期（默认今天）")
    parser.add_argument("--out", default=None, help="结果 JSON 路径")
    args = parser.parse_args()

    settings = bootstrap()
    init_db(settings.db_path)
    engine = SyncEngine(settings=settings)
    calendar = engine.calendar()
    latest = calendar[-1] if calendar else None
    # 用「已发布数据的最后一个交易日」作为快照日，避免抓到未来日期
    from app.db.lake import read_dataset

    daily = read_dataset("stock_daily", "normalized", date_col="trade_date")
    data_date = str(daily["trade_date"].max()) if not daily.empty else None
    snapshot_date = args.snapshot_date or data_date or latest or "unknown"

    print(f"[reference] 交易日历 {len(calendar)} 天，最后交易日 {latest}")
    payload: dict = {"generated_at": now_utc_iso(), "latest_trade_date": latest}

    print("[reference] 1/4 重建 ST 状态区间（namechange）")
    payload["st"] = rebuild_st_intervals(settings.db_path)
    print(f"           -> 区间 {payload['st'].get('intervals')} 段，涉及 {payload['st'].get('st_stocks')} 只 ST 股")

    print("[reference] 2/4 推导退市日期（daily 最后交易日近似）")
    payload["delist"] = rebuild_delist_info(settings.db_path)
    print(
        f"           -> 退市 {payload['delist'].get('delisted')} 只，"
        f"解析成功 {payload['delist'].get('resolved')}，未解析 {payload['delist'].get('unresolved')}"
    )

    print(f"[reference] 3/4 落盘申万成分快照 as_of={snapshot_date}")
    payload["snapshot"] = snapshot_sw_members(snapshot_date, settings.db_path)
    print(f"           -> {payload['snapshot'].get('rows')} 行，历史快照日 {payload['snapshot'].get('snapshot_dates')}")

    print("[reference] 4/4 历史成分近似还原（in_date + 剔除退市）")
    payload["membership"] = reconstruct_sw_membership(SNAPSHOT_DATES, settings.db_path)
    for snap in payload["membership"].get("snapshots", []):
        print(f"           -> {snap['date']}: {snap['members']} 只（剔除退市 {snap.get('excluded_delisted', 0)}）")

    payload["csi_weight"] = csi_weight_summary()
    print(
        f"[reference] 方案① 中证行业权重：{payload['csi_weight'].get('indices')} 个指数 / "
        f"{payload['csi_weight'].get('dates')} 期 / {payload['csi_weight'].get('rows')} 行"
    )

    with session_scope(settings.db_path) as session:
        from sqlalchemy import text

        payload["counts"] = {
            table: int(session.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
            for table in ("st_intervals", "delist_info", "sw_member_snapshot", "sw_membership_recon")
        }
    payload["datasets"] = sorted(DATASETS)

    out_path = Path(args.out) if args.out else settings.raw_dir / "p1_reference_result.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n[reference] 结果 -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
