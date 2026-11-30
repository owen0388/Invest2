"""保存 P7 结果快照（用于口径变更前后对照）。

    python scripts/p7_snapshot_results.py --tag before
    python scripts/p7_snapshot_results.py --tag after --out data/findings/p7_caliber_after.json

只读现有 findings/research 表，写成 JSON。不改任何数据。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.lake import layer_dir, read_dataset  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="快照 P7 结果")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    bootstrap()

    compare = read_dataset("p7_vehicle_compare", "findings")
    attr = read_dataset("p7_attribution", "findings")
    roles = read_dataset("p7_role_snapshot", "research", date_col="trade_date")

    keep_c = [
        "segment", "vehicle", "vehicle_key", "role", "top_n", "ann_return",
        "excess_ann", "gross_excess_ann", "cost_drag_ann", "ann_turnover",
        "sharpe", "max_drawdown", "random_p99_2", "periods", "cash_slot_share",
    ]
    keep_a = [
        "segment", "layer", "role", "top_n", "value", "board_excess",
        "random_board_mean", "stock_excess", "same_pool_random_mean",
        "same_pool_random_p99_2", "total_vs_random_board",
    ]
    payload = {
        "tag": args.tag,
        "generated_at": now_utc_iso(),
        "role_feature_source": "stock_daily.close" if args.tag == "before" else "stock_daily.close × stock_adj_factor",
        "compare": compare[[c for c in keep_c if c in compare.columns]].to_dict("records"),
        "attribution": attr[[c for c in keep_a if c in attr.columns]].to_dict("records"),
        "role_stats": {
            "rows": int(len(roles)),
            "dates": int(roles["trade_date"].nunique()) if not roles.empty else 0,
            "leader_share": float(roles["is_leader"].mean()) if not roles.empty else None,
            "core_share": float(roles["is_core"].mean()) if not roles.empty else None,
            "elastic_share": float(roles["is_elastic"].mean()) if not roles.empty else None,
            "excluded_share": float(roles["is_excluded"].mean()) if not roles.empty else None,
            "leader_core_overlap": int((roles["is_leader"] & roles["is_core"]).sum()) if not roles.empty else 0,
        },
    }

    out = Path(args.out) if args.out else layer_dir("findings") / f"p7_caliber_{args.tag}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[p7-snapshot] {args.tag} -> {out}")
    print(f"[p7-snapshot] compare {len(payload['compare'])} 行 / attribution {len(payload['attribution'])} 行 / "
          f"roles {payload['role_stats']['rows']:,} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
