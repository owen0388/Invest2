"""P7 刷新入口：角色画像 → 三载体对比 → 双层归因 → 执行约束审计。

    python scripts/refresh_p7.py                     # 全量重算并落盘
    python scripts/refresh_p7.py --check-idempotent  # 连跑两次比对内容指纹
    python scripts/refresh_p7.py --seeds 200         # 联调时减少随机种子
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.research.backtest import BtContext  # noqa: E402
from app.research.p7 import run_p7  # noqa: E402
from app.research.price_audit import run_price_audit  # noqa: E402


def _print(meta: dict, elapsed: float) -> None:
    print("=" * 80)
    print(f"[p7] 状态      : {meta.get('status')} / 角色快照 {meta.get('roles_rows'):,} 行 / "
          f"对比 {meta.get('compare_rows')} 行 / 种子 {meta.get('seeds')}")
    for r in meta.get("compare") or []:
        if r["vehicle_key"] in ("board", "etf") or r["role"] in ("leader", "core", "elastic", "random"):
            tag = r["vehicle"] + (f"-N{r['top_n']}" if r.get("top_n") else "")
            print(f"       {r['segment']:11s} {tag:18s} 超额 {_pp(r.get('excess_ann'))} "
                  f"毛超额 {_pp(r.get('gross_excess_ann'))} 成本 {_pp(r.get('cost_drag_ann'))} "
                  f"换手 {r.get('ann_turnover')}")
    print("[p7] 双层归因：")
    for a in meta.get("attribution") or []:
        if a["layer"] == "选板块贡献":
            print(f"       {a['segment']:11s} 选板块贡献 {_pp(a['value'])}"
                  f"（板块超额 {_pp(a['board_excess'])} − 随机选板块 {_pp(a['random_board_mean'])}）")
        else:
            print(f"       {a['segment']:11s} 选股贡献 {a['role']:8s} N={a['top_n']} "
                  f"{_pp(a['value'])}（个股超额 {_pp(a.get('stock_excess'))} − 板块超额 {_pp(a['board_excess'])}）"
                  f" 同池随机 {_pp(a.get('same_pool_random_mean'))}")
    print("[p7] 执行约束：")
    for row in (meta.get("exec_audit") or {}).get("rows", []):
        print(f"       {row['segment']:11s} {row['detail'][:32]:34s} {row['value']:>14s} rate={row['rate']}")
    print(f"[p7] 耗时      : {elapsed:.1f}s")
    print("=" * 80)


def _fingerprints() -> dict:
    from app.db.lake import read_dataset
    from app.research.findings import table_fingerprint

    out = {}
    spec = {
        "p7_role_snapshot": ("research", "trade_date"),
        "vehicle_quality": ("research", "trade_date"),
        "stock_quality": ("research", "trade_date"),
        "p7_vehicle_compare": ("findings", None),
        "p7_attribution": ("findings", None),
        "p7_exec_audit": ("findings", None),
        "p7_stock_periods": ("findings", "rebalance_date"),
    }
    for name, (layer, date_col) in spec.items():
        try:
            df = read_dataset(name, layer, date_col=date_col)
        except Exception:  # noqa: BLE001
            continue
        if df.empty:
            continue
        out[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df))}
    return out


def _pp(v) -> str:
    return "-" if v is None else f"{float(v) * 100:+6.2f}pp"


def main() -> int:
    parser = argparse.ArgumentParser(description="刷新 P7（角色画像 / 三载体 / 双层归因）")
    parser.add_argument("--check-idempotent", action="store_true")
    parser.add_argument("--seeds", type=int, default=None)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    bootstrap()
    ctx = BtContext.build(with_etf=True)
    started = time.monotonic()
    first = run_p7(ctx, persist=True, seeds=args.seeds or 1000)
    # 价格口径专项审计（个股复权 / ETF 复权 / 分红口径）：随主流程一并落盘，
    # 报告只读结果，不在报告脚本里重算
    audit = run_price_audit(persist=True)
    first["price_audit"] = {
        "stock_max_abs_diff": (audit.get("stock") or {}).get("universe", {}).get("max_abs_diff"),
        "stock_bwd_equivalence": (audit.get("stock") or {}).get("bwd_equivalence", {}).get("max_abs_diff"),
        "etf_resolver_max_abs_diff": (audit.get("etf") or {}).get("resolver_check", {}).get("max_abs_diff"),
        "etf_checked": (audit.get("etf") or {}).get("resolver_check", {}).get("checked"),
        "dividend_annual_gap": (audit.get("dividend_gap") or {}).get("annual_gap"),
    }
    pa = first["price_audit"]
    _sd = pa.get("stock_max_abs_diff")
    _ed = pa.get("etf_resolver_max_abs_diff")
    _gd = pa.get("dividend_annual_gap")
    _s_txt = format(_sd, ".2e") if _sd is not None else "-"
    _e_txt = "0（未漏乘）" if _ed == 0 else str(_ed)
    _g_txt = format(_gd * 100, "+.2f") + "pp" if _gd is not None else "-"
    print(f"[p7] 价格审计  : 个股复权 vs pct_chg 最大差 {_s_txt} / ETF 解析器 vs 复权 {_e_txt} / 分红年化差 {_g_txt}")
    first["fingerprints"] = _fingerprints()
    _print(first, time.monotonic() - started)

    rc = 0
    if args.check_idempotent:
        from app.db.lake import read_dataset
        from app.research.findings import table_fingerprint

        tables = ("p7_role_snapshot", "p7_vehicle_compare", "p7_attribution", "p7_exec_audit")
        before = {}
        for t in tables:
            try:
                layer = "research" if t == "p7_role_snapshot" else "findings"
                before[t] = table_fingerprint(read_dataset(t, layer, date_col="trade_date" if layer == "research" else None))
            except Exception:  # noqa: BLE001
                before[t] = None
        second = run_p7(ctx, persist=True, seeds=args.seeds or 1000)
        same = True
        for t in tables:
            try:
                layer = "research" if t == "p7_role_snapshot" else "findings"
                after = table_fingerprint(read_dataset(t, layer, date_col="trade_date" if layer == "research" else None))
            except Exception:  # noqa: BLE001
                after = None
            if before[t] != after:
                same = False
                print(f"           ! {t}: {before[t]} -> {after}")
        print(f"[p7] 幂等校验  : {'一致' if same else '不一致'}")
        rc = 0 if same else 1

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(first, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
