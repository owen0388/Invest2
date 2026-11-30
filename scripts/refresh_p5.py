"""P5 刷新入口。

    python scripts/refresh_p5.py                        # 全量重算并落盘
    python scripts/refresh_p5.py --check-idempotent     # 连算两次比对内容指纹
    python scripts/refresh_p5.py --seeds 200            # 联调时减少随机种子数

例行产物：上游不变时，重复运行的内容指纹必须完全一致。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.research.p5 import refresh_p5  # noqa: E402


def _print_summary(meta: dict, elapsed: float) -> None:
    print("=" * 78)
    dim = meta.get("dimensions") or {}
    print(f"[p5] 新维度    : {dim.get('status')} / {dim.get('rows')} 行 / {dim.get('boards')} 板块 "
          f"/ {dim.get('first_date')} ~ {dim.get('last_date')}")
    if dim.get("available"):
        print(f"[p5] 维度可用性: {dim.get('available')}")

    diag = meta.get("diagnostics") or {}
    print(f"[p5] 诊断矩阵  : {diag.get('status')} / {diag.get('rows')} 行 / "
          f"{diag.get('factors')} 因子 / 相关 {diag.get('correlation_rows')} 对")
    q = (diag.get("qualified") or {})
    print(f"[p5] 体检通过  : {q.get('passed')}")
    for row in (q.get("table") or []):
        flag = "OK " if row.get("ok") else "NG "
        print(f"       {flag}{row.get('factor'):14s} {row.get('reason')}")

    val = meta.get("validation") or {}
    dec = val.get("decision") or {}
    print(f"[p5] 路线判定  : {dec.get('verdict')} ({dec.get('label')})")
    if dec.get("values"):
        print(f"       数值 {dec.get('values')}")
    print(f"[p5] OOS       : {len(val.get('oos') or [])} 组合")
    wf = val.get("walk_forward") or {}
    print(f"[p5] walk-fwd  : {wf.get('n_windows')} 窗（OOS {wf.get('n_oos_windows')}）/ "
          f"均值超额 {wf.get('mean_excess_bench')} / 相对等权 {wf.get('mean_excess_equal')}")

    attr = meta.get("attribution") or {}
    print(f"[p5] 归因      : {attr.get('status')} / {attr.get('periods')} 期 / "
          f"月度序列 {attr.get('monthly')}")
    if attr.get("totals"):
        print(f"       {attr.get('totals')}")

    v2 = meta.get("v2") or {}
    print(f"[p5] V2        : {v2.get('status')}")
    if v2.get("status") == "ok":
        print(f"       V2 跑赢 V1 {v2.get('v2_beats_v1')}/{v2.get('n_combos')}，"
              f"跑赢等权 {v2.get('v2_beats_equal')}/{v2.get('n_combos')}，"
              f"跑赢随机 P99.2 {v2.get('v2_beats_random_p99_2')}/{v2.get('n_combos')}")
        print(f"       规则差异 {v2.get('rule_diff')}")
    elif v2.get("reason"):
        print(f"       {v2.get('reason')}")

    for name, item in (meta.get("fingerprints") or {}).items():
        print(f"[p5] 指纹 {name:26s}: {item['fingerprint']}  ({item['rows']:,} 行)")
    print(f"[p5] 耗时      : {elapsed:.1f}s")
    print(f"[p5] 清单      : {meta.get('manifest_path')}")
    print("=" * 78)


def main() -> int:
    parser = argparse.ArgumentParser(description="刷新 P5（新维度 / 诊断矩阵 / 样本外验证 / V2）")
    parser.add_argument("--check-idempotent", action="store_true", help="连续两次运行并比对内容指纹")
    parser.add_argument("--seeds", type=int, default=None, help="随机对照种子数（默认 1000）")
    parser.add_argument("--skip-dimensions", action="store_true", help="跳过维度重建（复用已有 board_dimension）")
    parser.add_argument("--no-v2", action="store_true", help="跳过 V2 回测")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    bootstrap()
    started = time.monotonic()
    first = refresh_p5(
        seeds=args.seeds, skip_dimensions=args.skip_dimensions, run_v2_flag=not args.no_v2
    )
    elapsed = time.monotonic() - started
    _print_summary(first, elapsed)

    rc = 0
    if args.check_idempotent:
        second = refresh_p5(
            seeds=args.seeds, skip_dimensions=args.skip_dimensions, run_v2_flag=not args.no_v2
        )
        same = all(
            first["fingerprints"].get(k, {}).get("fingerprint")
            == second["fingerprints"].get(k, {}).get("fingerprint")
            for k in first.get("fingerprints", {})
        )
        print(f"[p5] 幂等校验  : {'一致' if same else '不一致'}")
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
