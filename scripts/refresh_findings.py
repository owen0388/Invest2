"""Layer 4 刷新入口。

    python scripts/refresh_findings.py                 # 全量重算并落盘 data/findings/
    python scripts/refresh_findings.py --check-idempotent   # 连算两次比对内容指纹

findings 是例行产物：上游数据不变时，重复运行的内容指纹必须完全一致。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.research.findings import refresh_findings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="刷新 Layer 4（信号统计 / 稳定性 / 相关性）")
    parser.add_argument("--check-idempotent", action="store_true", help="连续两次运行并比对内容指纹")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    bootstrap()
    started = time.monotonic()
    first = refresh_findings()
    elapsed = time.monotonic() - started

    print("=" * 74)
    print(f"[layer4] 面板      : {first['panel'].get('rows'):,} 行 / {first['panel'].get('boards')} 板块 "
          f"/ {first['panel'].get('first_date')} ~ {first['panel'].get('last_date')}")
    print(f"[layer4] 首分位日  : {first['panel'].get('first_quantile_date')}")
    print(f"[layer4] 信号统计  : {first['signal_stats'].get('rows'):,} 行 / "
          f"{first['signal_stats'].get('signals')} 信号 / events 中位数 {first['signal_stats'].get('median_events')}")
    print(f"[layer4] 稳定性    : 可用对 {first['stability'].get('eligible_pairs')} / "
          f"不稳定 {first['stability'].get('unstable_pairs')}")
    print(f"[layer4] 相关性    : 最大非对角相关 {first['correlation'].get('max_abs_offdiag_corr')}")
    adm = first.get("admission") or {}
    print(f"[layer4] pooled 准入: 通过 {len(adm.get('passed', []))}/{len(adm.get('factors', []))} "
          f"{adm.get('passed')}")
    comp = first.get("composite") or {}
    print(f"[layer4] 复合信号  : {comp.get('status')} / {comp.get('rows')} 行 / 因子 {comp.get('factors')}")
    bt = first.get("backtest") or {}
    print(f"[layer4] 回测      : {bt.get('status')} / summary {bt.get('summary_rows')} 行 / "
          f"period {bt.get('period_rows')} 行 / tracks {bt.get('tracks')}")
    print(f"[layer4] ETF 映射  : {first.get('etf_map', {}).get('executable')}/"
          f"{first.get('etf_map', {}).get('rows')} 可执行")
    for name, item in (first.get("fingerprints") or {}).items():
        print(f"[layer4] 指纹 {name:20s}: {item['fingerprint']}  ({item['rows']:,} 行)")
    print(f"[layer4] 耗时      : {elapsed:.1f}s")
    if first.get("status") == "no_signal_passed":
        print("[layer4] ! 没有任何因子通过 pooled 准入 —— 按规则显式停止，不降阈、不继续")
        print(f"[layer4] 未通过原因：")
        for row in first.get("admission", {}).get("factors", []):
            print(f"           - {row['factor']}: {row['reason']}")
    print(f"[layer4] 清单      : {first.get('manifest_path')}")

    rc = 0
    if args.check_idempotent:
        second = refresh_findings()
        same = all(
            (first["fingerprints"].get(k, {}).get("fingerprint") == second["fingerprints"].get(k, {}).get("fingerprint"))
            for k in first.get("fingerprints", {})
        )
        print(f"[layer4] 幂等校验  : {'一致' if same else '不一致'}")
        if not same:
            for k in first.get("fingerprints", {}):
                a = first["fingerprints"][k]["fingerprint"]
                b = second["fingerprints"].get(k, {}).get("fingerprint")
                if a != b:
                    print(f"           ! {k}: {a} -> {b}")
            rc = 1
    print("=" * 74)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(first, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if first.get("status") == "no_signal_passed":
        rc = rc or 3
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
