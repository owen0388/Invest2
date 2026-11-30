"""检查数据是否需要刷新（只读，不改任何东西）。

判断依据：`trade_cal` 的交易日 × 各层最新日期。
收盘后 16:00 起，当日数据才算「应该已经可得」——早于这个时点检查，不会把当天误报为缺失。

用法：
    python scripts/check_fresh.py           # 人看
    python scripts/check_fresh.py --json    # 机器读（返回码：0=新鲜 1=需刷新）

返回码设计成 0/1，是为了能直接挂在计划任务或 CI 里做判断。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.db.lake import read_dataset  # noqa: E402

# 收盘后多久算「数据应该有了」。Tushare 日线通常 15:30~16:00 之间就绪，
# 取 16:00 是为了宁可晚判、不误报。
READY_AFTER = time(16, 0)

# 检查项：(数据集, 层, 说明, 是否关键)
CHECKS: tuple[tuple[str, str, str, bool], ...] = (
    ("stock_daily", "normalized", "个股日线（最底层，决定其他层能不能算）", True),
    ("board_trend", "research", "板块行情/均线（驾驶舱输入）", True),
    ("board_breadth", "research", "板块广度（驾驶舱输入）", True),
    ("board_dimension", "research", "估值/拥挤/资金分位（5+4 规则输入）", True),
    ("composite", "findings", "复合信号（W-buffer 排名输入）", True),
    ("p8_board_rank", "research", "板块榜快照（展示层）", False),
    ("p8_cockpit_snapshot", "research", "驾驶舱快照（展示层）", False),
)


def open_days() -> list[str]:
    cal = read_dataset("trade_cal", "normalized", date_col="cal_date")
    if cal.empty:
        return []
    opened = cal[cal["is_open"].astype(int) == 1]
    return sorted({str(d) for d in opened["cal_date"].dropna()})


def asof(now: datetime | None = None) -> str | None:
    """当前「应当已有数据」的最后一个交易日。"""
    now = now or datetime.now()
    cal = open_days()
    if not cal:
        return None
    today = now.strftime("%Y-%m-%d")
    if today in cal and now.time() < READY_AFTER:
        prior = [d for d in cal if d < today]
        return prior[-1] if prior else None
    eligible = [d for d in cal if d <= today]
    return eligible[-1] if eligible else None


def board_coverage() -> dict[str, int]:
    """每个交易日的板块数量：用来判断「当天数据是否发全」。"""
    try:
        trend = read_dataset("board_trend", "research", date_col="trade_date")
    except Exception:  # noqa: BLE001
        return {}
    if trend.empty:
        return {}
    g = trend.groupby(trend["trade_date"].astype(str))["board_id"].nunique()
    return {str(k): int(v) for k, v in g.items()}


def latest(dataset: str, layer: str) -> str | None:
    try:
        df = read_dataset(dataset, layer, date_col="trade_date")
    except Exception:  # noqa: BLE001
        return None
    if df.empty:
        return None
    return str(df["trade_date"].max())


def inspect(now: datetime | None = None) -> dict[str, Any]:
    cal = open_days()
    target = asof(now)
    rows: list[dict[str, Any]] = []
    for dataset, layer, note, critical in CHECKS:
        last = latest(dataset, layer)
        missing: list[str] = []
        if target and last:
            missing = [d for d in cal if last < d <= target]
        elif target and not last:
            missing = [d for d in cal if d == target]
        rows.append({
            "dataset": dataset, "layer": layer, "note": note, "critical": critical,
            "last_date": last, "missing_days": missing, "stale": bool(missing),
        })
    stale = [r for r in rows if r["stale"]]
    need = [r for r in stale if r["critical"]]

    # 当日数据是否「上游还没发全」：板块表只写进少数板块时，刷新也没用，
    # 只能等；这时不该报「需要刷新」，而应报「等待上游」。
    cov = board_coverage()
    partial: str | None = None
    if cov and target:
        latest_raw = max(cov)
        if latest_raw == target and cov[latest_raw] < 170:
            partial = latest_raw
            need = [r for r in need if set(r["missing_days"]) - {partial}]

    return {
        "checked_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "asof": target,
        "ready_after": READY_AFTER.strftime("%H:%M"),
        "rows": rows,
        "stale": stale,
        "need_refresh": bool(need),
        "partial_day": partial,
        "partial_boards": cov.get(partial, 0) if partial else None,
        "missing_days": sorted({d for r in stale for d in r["missing_days"] if d != partial}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="检查数据是否落后于交易日")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    info = inspect()
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 1 if info["need_refresh"] else 0

    print("=" * 74)
    print(f"数据新鲜度检查　{info['checked_at']}　应到 {info['asof']}（{info['ready_after']} 后算当日可得）")
    print("=" * 74)
    for r in info["rows"]:
        flag = "落后" if r["stale"] else "最新"
        gap = f" 缺 {len(r['missing_days'])} 天" if r["missing_days"] else ""
        mark = "*" if r["critical"] else " "
        print(f"{mark} {r['dataset']:22s} {str(r['last_date']):12s} {flag:4s}{gap:10s} {r['note']}")
    print("-" * 74)
    if info.get("partial_day"):
        print(f"结论：{info['partial_day']} 的上游数据尚未发全（板块表只有 "
              f"{info['partial_boards']} 个板块），现在刷新也补不齐，等发布后再跑一次。")
        print("      展示层已自动回退到上一个完整交易日，看板不会展示残缺日。")
        print("=" * 74)
        return 0
    if info["need_refresh"]:
        days = info["missing_days"]
        print(f"结论：需要刷新。缺失交易日 {len(days)} 个：{', '.join(days[:8])}"
              f"{' ...' if len(days) > 8 else ''}")
        print("      执行：python scripts/refresh_now.py")
    elif info["stale"]:
        print("结论：底层数据是新的，只有展示层落后。执行：python scripts/build_p8_snapshot.py")
    else:
        print("结论：全部为最新，无需刷新。")
    print("=" * 74)
    print("* = 关键层（缺了会导致下游算不出来）")
    return 1 if info["need_refresh"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
