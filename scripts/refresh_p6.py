"""P6 刷新入口。

    python scripts/refresh_p6.py                     # 全量重算并落盘
    python scripts/refresh_p6.py --check-idempotent  # 连跑两次比对内容指纹
    python scripts/refresh_p6.py --seeds 200         # 联调时减少随机种子

上游不变时，重复运行的内容指纹必须完全一致。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.research.p6 import refresh_p6  # noqa: E402


def _print(meta: dict, elapsed: float) -> None:
    print("=" * 78)
    fund = meta.get("fundamental") or {}
    print(f"[p6] 基本面维度: {fund.get('status')} / {fund.get('rows')} 行 / "
          f"{fund.get('boards')} 板块 / {fund.get('first_date')} ~ {fund.get('last_date')}")

    diag = meta.get("diagnostics") or {}
    q = diag.get("qualified") or {}
    print(f"[p6] 升级门禁  : {diag.get('status')} / {diag.get('rows')} 行 / 相关 {diag.get('correlation_rows')} 对")
    print(f"       新因子过门: {q.get('passed')}")
    print(f"       旧因子过门: {q.get('old_passed')}")
    for row in (q.get("table") or []):
        flag = "OK " if row.get("ok") else "NG "
        print(f"       {flag}{row.get('factor'):12s} {row.get('reason')}")

    to = meta.get("turnover") or {}
    print(f"[p6] 换手诊断  : {to.get('status')} / {to.get('windows')} 窗")
    for d in (to.get("decomposition") or []):
        print(f"       {d['group']:9s} 净变化 {d['net_change_pp']:+.2f}pp "
              f"= 毛超额 {d['gross_change_pp']:+.2f}pp + 成本 {d['cost_change_pp']:+.2f}pp "
              f"（年化换手 {d['turnover_from']:.1f} -> {d['turnover_to']:.1f}）")

    v3 = meta.get("v3") or {}
    print(f"[p6] V3        : {v3.get('status')}")
    if v3.get("status") == "ok":
        print(f"       {v3.get('v3_dirs')} / 跑赢V1 {v3.get('v3_beat_v1')}/{v3.get('n_combos')}"
              f"、跑赢等权 {v3.get('v3_beat_equal')}/{v3.get('n_combos')}"
              f"、跑赢随机P99.2 {v3.get('v3_beat_random')}/{v3.get('n_combos')}")
        print(f"       IS-WF {v3.get('wf')}")
    elif v3.get("reason"):
        print(f"       {v3.get('reason')}")

    for name, item in (meta.get("fingerprints") or {}).items():
        print(f"[p6] 指纹 {name:24s}: {item['fingerprint']}  ({item['rows']:,} 行)")
    print(f"[p6] 耗时      : {elapsed:.1f}s")
    print(f"[p6] 清单      : {meta.get('manifest_path')}")
    print("=" * 78)


def main() -> int:
    parser = argparse.ArgumentParser(description="刷新 P6（基本面景气 / 升级门禁 / 换手诊断 / V3）")
    parser.add_argument("--check-idempotent", action="store_true")
    parser.add_argument("--seeds", type=int, default=None)
    parser.add_argument("--skip-fundamental", action="store_true")
    parser.add_argument("--skip-v3", action="store_true")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    bootstrap()
    started = time.monotonic()
    first = refresh_p6(
        seeds=args.seeds, skip_fundamental=args.skip_fundamental, skip_v3=args.skip_v3
    )
    _print(first, time.monotonic() - started)

    rc = 0
    if args.check_idempotent:
        second = refresh_p6(
            seeds=args.seeds, skip_fundamental=args.skip_fundamental, skip_v3=args.skip_v3
        )
        same = all(
            first["fingerprints"].get(k, {}).get("fingerprint")
            == second["fingerprints"].get(k, {}).get("fingerprint")
            for k in first.get("fingerprints", {})
        )
        print(f"[p6] 幂等校验  : {'一致' if same else '不一致'}")
        if not same:
            for k in first.get("fingerprints", {}):
                a = first["fingerprints"][k]["fingerprint"]
                b = second["fingerprints"].get(k, {}).get("fingerprint")
                if a != b:
                    print(f"           ! {k}: {a} -> {b}")
            rc = 1

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(first, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
