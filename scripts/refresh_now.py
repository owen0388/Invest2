"""一键补齐缺失交易日（PowerShell / 计划任务都调它）。

做的事，按顺序：

1. 用 `check_fresh` 判断缺哪几个交易日；
2. 缺失的**较早**交易日：只跑 Layer2 同步 + Layer3（不做 Layer4，省时间）；
3. **最后一个**交易日：跑完整链路（Layer4 + P8/P8.5 快照与账本）；
4. 再检查一遍，打印结果。

为什么 Layer4 只跑一次：`refresh_findings()` 是从全历史重算的，
逐日调用等于把同一份重计算 N 遍；跑一次就能覆盖所有补齐的日期。

用法：
    python scripts/refresh_now.py --dry-run     # 只看计划，不动数据
    python scripts/refresh_now.py               # 真跑
    python scripts/refresh_now.py --max-days 5  # 最多补 5 天（防手滑补半年）
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_fresh  # noqa: E402


def _run(args: list[str]) -> tuple[int, str]:
    """跑一个子进程，返回 (返回码, 末尾输出)。"""
    proc = subprocess.run(  # noqa: S603
        [sys.executable, *args], cwd=str(ROOT), capture_output=True, text=True
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = "\n".join(out.strip().splitlines()[-6:])
    return proc.returncode, tail


class _Tee:
    """把输出同时写到屏幕与日志文件——计划任务没有控制台，日志是唯一线索。"""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, data: str) -> int:
        for st in self.streams:
            st.write(data)
            st.flush()
        return len(data)

    def flush(self) -> None:
        for st in self.streams:
            st.flush()


def _start_log() -> Path:
    log_dir = ROOT / "data" / "findings"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"refresh_{datetime.now():%Y%m%d}.log"
    fh = open(path, "a", encoding="utf-8")
    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)
    print(f"\n{'=' * 60}\n[{datetime.now():%Y-%m-%d %H:%M:%S}] refresh_now 开始")
    return path


LOCK_FILE = ROOT / "data" / ".refresh.lock"


def _acquire_lock() -> Path:
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOCK_FILE.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S}\n", encoding="utf-8")
    return LOCK_FILE


def _release_lock() -> None:
    try:
        LOCK_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="补齐缺失交易日")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-log", action="store_true", help="不写日志文件")
    parser.add_argument("--max-days", type=int, default=10, help="单次最多补几天（默认 10）")
    parser.add_argument("--full-findings", action="store_true",
                        help="连同 P4 回测一起刷新（很慢，且会重写已验收的回测表）；日更不需要")
    args = parser.parse_args()

    if not args.no_log:
        _start_log()

    if not args.dry_run:
        _acquire_lock()
    try:
        return _run_refresh(args)
    finally:
        if not args.dry_run:
            _release_lock()


def _run_refresh(args: argparse.Namespace) -> int:

    info = check_fresh.inspect()
    days = info["missing_days"]
    partial = info.get("partial_day")
    print(f"[refresh] 应到 {info['asof']}，缺失 {len(days)} 个交易日")
    if not days and partial:
        # 当日「日期存在但板块没发全」：check_fresh 已把它从 missing_days 里剔除，
        # 但底层数据仍需再抓一次——否则这里会一直走「仅重建快照」分支，
        # 申万指数永远补不进来（反复运行 publish 也无效）。
        boards = info.get("partial_boards")
        print(f"[refresh] {partial} 只到了 {boards} 个板块（正常 ≥170），先尝试补这一天")
        if not args.dry_run:
            code, tail = _run(["scripts/schedule_daily.py", "--date", partial,
                               "--findings", "composite", "--p8", "never"])
            if code != 0:
                print(f"[refresh] 补数失败（退出码 {code}）：\n{tail}")
                return 3
            after = check_fresh.inspect()
            if after.get("partial_day") == partial:
                print(f"[refresh] {partial} 上游仍未发全（板块数 {after.get('partial_boards')}）"
                      f"，展示层继续回退到上一个完整交易日；稍后重跑即可")
                code, tail = _run(["scripts/build_p8_snapshot.py"])
                return 1
            print("[refresh] 已补齐，继续重建快照")
            code, tail = _run(["scripts/build_p8_snapshot.py"])
            print(tail)
            return 0 if code == 0 else 1
        return 0

    if not days:
        snappy = [r for r in info["rows"] if r["stale"]]
        if snappy:
            print("[refresh] 底层数据已是最新，仅展示层落后 → 重建 P8/P8.5 快照")
            if not args.dry_run:
                code, tail = _run(["scripts/build_p8_snapshot.py"])
                print(tail)
                return 0 if code == 0 else 1
        print("[refresh] 已是最新，无需操作")
        return 0

    if len(days) > args.max_days:
        print(f"[refresh] 缺失 {len(days)} 天超过上限 {args.max_days}；"
              f"确认要补请加 --max-days {len(days)}")
        return 2

    plan: list[list[str]] = []
    for d in days[:-1]:
        plan.append(["scripts/schedule_daily.py", "--date", d, "--findings", "never", "--p8", "never"])
    findings_mode = "always" if args.full_findings else "composite"
    # 最后一天在 schedule_daily 里用 --p8 never，统一交给下一步 build_p8_snapshot.py 跑一遍完整快照
    # （含价格审计、驾驶舱、产业链、全市场公司研究、7 年实证与影子账本），避免重复计算与重复拉巨潮公告。
    plan.append(["scripts/schedule_daily.py", "--date", days[-1],
                 "--findings", findings_mode, "--p8", "never"])
    plan.append(["scripts/build_p8_snapshot.py"])

    print("[refresh] 计划：")
    for step in plan:
        print("   ", " ".join(step))
    if args.dry_run:
        print("[refresh] --dry-run：只打印，不执行")
        return 0

    for i, step in enumerate(plan, 1):
        # step 形如 [script, "--date", D, "--findings", ...]，日期在索引 3
        label = f"schedule {step[3]}" if step[0].endswith("schedule_daily.py") else "build_p8_snapshot"
        print(f"\n[refresh] ({i}/{len(plan)}) {label} …", flush=True)
        code, tail = _run(step)
        if code != 0:
            print(f"[refresh] 失败（退出码 {code}），末尾输出：\n{tail}")
            return 3
        print(f"[refresh] 完成 {label}")
        if tail:
            print("\n".join("      " + line for line in tail.splitlines()))

    after = check_fresh.inspect()
    still = after["missing_days"]
    if still:
        print(f"[refresh] 仍有缺失：{', '.join(still[:8])}——可能上游当日数据尚未发布")
        return 1
    print(f"[refresh] 全部补齐，当前最新交易日 {after['asof']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
