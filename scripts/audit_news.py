"""东方财富新闻「温和采集」原型验证。

一次运行内完成：
1. 拉取最新 1~2 页资讯列表（串行、间隔 3~5 秒、总请求 <= 每日上限）；
2. 结构化去重入库（news_id / source_url / content_hash 三把锁）；
3. 词典实体链接（公司/板块/主题）；
4. 重复拉取第 1 页，实测「增量去重」效果；
5. 产出 ``data/raw/news_audit_result.json``（成功率、耗时、字段完整度、去重率、
   是否触发熔断、指数退避状态）。

用法::

    python scripts/audit_news.py                  # 默认 2 页 + 1 次重复页验证
    python scripts/audit_news.py --pages 1 --no-refetch-check
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.repositories import IngestionRunRepository, NewsRepository  # noqa: E402
from app.db.sqlite import init_db, session_scope  # noqa: E402
from app.providers.eastmoney_news import EastMoneyNewsClient  # noqa: E402
from app.providers.news_linker import NewsLinker  # noqa: E402
from app.schemas.news import NewsInsertStatus  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="东方财富新闻温和采集原型验证")
    parser.add_argument("--pages", type=int, default=None, help="本次拉取页数（默认取 .env NEWS_MAX_PAGES）")
    parser.add_argument("--no-refetch-check", action="store_true", help="跳过重复页去重验证")
    parser.add_argument("--out", default=None, help="审计结果 JSON 路径")
    args = parser.parse_args()

    settings = bootstrap()
    init_db(settings.db_path)

    started = time.monotonic()
    payload: dict = {
        "generated_at": now_utc_iso(),
        "source": "eastmoney",
        "policy": {
            "serial_concurrency": 1,
            "interval_range_s": [settings.news_min_interval, settings.news_max_interval],
            "daily_request_limit": settings.news_daily_request_limit,
            "max_pages": args.pages or settings.news_max_pages,
            "proxy_rotation": False,
            "respect_robots": True,
        },
    }

    with session_scope() as session:
        run_repo = IngestionRunRepository(session)
        used_today = run_repo.requests_today("eastmoney")
        budget = max(0, settings.news_daily_request_limit - used_today)
        linker = NewsLinker.from_session(session)

        client = EastMoneyNewsClient(settings=settings)
        result = client.collect(
            session,
            max_pages=args.pages or settings.news_max_pages,
            linker=linker,
            daily_budget=budget,
        )
        payload["collect"] = result.to_dict()
        payload["budget"] = {
            "limit": settings.news_daily_request_limit,
            "used_before": used_today,
            "granted": budget,
            "used_now": result.requests_made,
        }
        payload["dictionary_size"] = linker.dictionary_size

        # ---- 增量去重实测：重复拉取第 1 页 ----
        refetch: dict = {"performed": False}
        remaining = max(0, budget - result.requests_made)
        if not args.no_refetch_check and remaining >= 1 and result.status == "ok":
            refetch = {"performed": True, "counts": {}, "new_items": 0, "duplicates": 0, "status": "ok"}
            news_repo = NewsRepository(session)
            try:
                items = client.fetch_page(1, settings.news_page_size)
                for item in items:
                    candidate, _ = client.build_candidate(item, linker)
                    status = news_repo.insert(candidate)
                    refetch["counts"][status.value] = refetch["counts"].get(status.value, 0) + 1
                    if status is NewsInsertStatus.INSERTED:
                        refetch["new_items"] += 1
                    else:
                        refetch["duplicates"] += 1
                refetch["fetched"] = len(items)
                refetch["dedup_rate"] = (
                    round(refetch["duplicates"] / len(items), 4) if items else 0.0
                )
            except Exception as exc:  # noqa: BLE001
                refetch["status"] = "failed"
                refetch["error"] = f"{type(exc).__name__}: {exc}"
        payload["incremental_dedup"] = refetch

        payload["totals"] = {
            "news_rows": news_repo_count(session),
            "requests_total": result.requests_made + (1 if refetch.get("performed") else 0),
            "elapsed_s": round(time.monotonic() - started, 2),
        }
        payload["breaker"] = client.breaker.snapshot()
        payload["run_history"] = [
            {
                "started_at": run.started_at,
                "request_count": run.request_count,
                "rows_written": run.rows_written,
                "failure_count": run.failure_count,
                "circuit_state": run.circuit_state,
            }
            for run in run_repo.recent("eastmoney", limit=5)
        ]
        if result.inserted == 0 and result.duplicates > 0 and result.items_parsed > 0:
            payload["run_note"] = "incremental_rerun_all_duplicates"
        payload["status"] = (
            "PASS"
            if result.status == "ok" and result.http_success > 0
            else ("CONDITIONAL PASS" if result.status == "daily_limit_reached" else "FAIL")
        )

    out_path = Path(args.out) if args.out else settings.news_audit_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    c = payload["collect"]
    print("=" * 74)
    print(f"[audit_news] 状态      : {payload['status']}")
    print(f"[audit_news] 请求/成功 : {c['requests_made']} / {c['http_success']}（预算 {payload['budget']['granted']}）")
    print(f"[audit_news] 解析/入库 : {c['items_parsed']} 条 / 新增 {c['items_inserted']}，重复 {c['duplicates']}")
    print(f"[audit_news] 耗时      : {c['elapsed_s']}s（请求间隔 {c['intervals_s']}）")
    print(f"[audit_news] 实体链接  : 命中 {c['entity_linking']['matched']} 条（词典 {payload['dictionary_size']} 词）")
    print(f"[audit_news] 熔断      : {payload['breaker']['state']} / 触发={c['triggered_breaker']}")
    if refetch.get("performed"):
        print(f"[audit_news] 增量去重  : 重拉 {refetch.get('fetched')} 条 -> 重复 {refetch.get('duplicates')}，"
              f"新增 {refetch.get('new_items')}（去重率 {refetch.get('dedup_rate')}）")
    print(f"[audit_news] 字段完整度: {c['field_completeness']}")
    print(f"[audit_news] 结果文件  : {out_path}")
    print("=" * 74)
    if c.get("errors"):
        for err in c["errors"]:
            print(f"  ! {err}")
    return 0 if payload["status"] != "FAIL" else 1


def news_repo_count(session) -> int:
    return NewsRepository(session).count()


if __name__ == "__main__":
    raise SystemExit(main())
