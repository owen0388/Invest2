"""Layer 3 一键刷新（板块注册 / 成员版本 / 趋势 / 广度 / 催化线索）。

    python scripts/refresh_layer3.py                    # 全量（2020-01-02 起）
    python scripts/refresh_layer3.py --start 2026-10-01 # 只重算近期（内部仍带 lookback）
    python scripts/refresh_layer3.py --with-news        # 额外采集一次新闻（受 10 次/日上限）
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.research.common import latest_published_date  # noqa: E402
from app.research.runner import refresh_all  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="刷新 Layer 3 研究层")
    parser.add_argument("--start", default="2020-01-02")
    parser.add_argument("--end", default=None)
    parser.add_argument("--with-news", action="store_true", help="额外执行一次东财新闻采集（受限流约束）")
    parser.add_argument("--news-pages", type=int, default=2)
    parser.add_argument(
        "--check-idempotent",
        action="store_true",
        help="刷新前后对同一窗口取内容哈希，验证重算不产生漂移",
    )
    args = parser.parse_args()

    bootstrap()
    started = time.monotonic()

    before = None
    if args.check_idempotent:
        from app.research.idempotent import window_fingerprint

        window_end = args.end or latest_published_date()
        before = [
            window_fingerprint(ds, args.start, window_end) for ds in ("board_trend", "board_breadth")
        ]
        print(f"[layer3] 刷新前指纹: {[(b['dataset'], b['fingerprint'], b['rows']) for b in before]}")

    result = refresh_all(start=args.start, end=args.end, with_news=args.with_news, news_pages=args.news_pages)

    print("=" * 74)
    print(f"[layer3] 板块        : {result['boards']}")
    print(f"[layer3] 成员版本    : csi={result['member_version']['csi_events']} sw={result['member_version']['sw_events']}")
    print(f"[layer3] 趋势        : {result['trend'].get('rows')} 行 / {result['trend'].get('boards')} 板块 "
          f"/ 首日完整率 {result['trend'].get('first_day_complete_ratio')}")
    print(f"[layer3] 广度(中证)  : {result['breadth_csi'].get('rows')} 行")
    print(f"[layer3] 广度(申万)  : {result['breadth_sw'].get('rows')} 行")
    print(f"[layer3] 新闻信号    : {result['news'].get('status')} / {result['news'].get('rows', 0)} 行")
    print(f"[layer3] 耗时        : {time.monotonic() - started:.1f}s")
    print(f"[layer3] 清单        : {result['manifest_path']}")

    rc = 0
    if args.check_idempotent and before is not None:
        from app.research.idempotent import compare_windows, window_fingerprint

        window_end = args.end or latest_published_date()
        after = [
            window_fingerprint(ds, args.start, window_end) for ds in ("board_trend", "board_breadth")
        ]
        verdict = compare_windows(list(zip(before, after)))
        print(f"[layer3] 幂等校验    : {'一致' if verdict['identical'] else '不一致 ' + str(verdict['diffs'])}")
        rc = 0 if verdict["identical"] else 1
    print("=" * 74)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
