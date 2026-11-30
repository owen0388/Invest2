"""东财正文采集探测（一次性，≤10 次请求，不建管道）。

P4 指令第 2 节第 4 条：本次会话内探测 ≤10 篇正文页，沿用 P0 的 ``failure_threshold=1``——
首次遇到 403/429/验证码立即熔断停止并记录结果，**不做重试**。

探测目的（决定 P5 要不要建全量事件管道）：
1. 编码是否稳定（UTF-8 / GBK 混用会让正文抽取炸掉）；
2. 正文抽取能否稳定命中（有没有固定 DOM 锚点）；
3. 反爬触发情况（列表接口能过，不代表正文页能过）。

红线条条执行：串行、间隔 3~5s、总量 ≤10 次、单次失败即熔断、不重试、不带 cookie、不模拟登录。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.providers.base import (  # noqa: E402
    BlockedError,
    CircuitOpenError,
    NetworkError,
    RateLimitedError,
)
from app.providers.eastmoney_news import (  # noqa: E402
    DailyLimitExceeded,
    EastMoneyNewsClient,
    html_to_text,
)

MAX_ARTICLES = 9  # + 1 次列表请求 = 10 次上限

# 东财正文的几种常见容器（命中即用，避免依赖第三方解析库）
SELECTORS = (
    r'<div[^>]+id="ContentBody"[^>]*>(.*?)</div>\s*</div>',
    r'<div[^>]+class="txtinfos"[^>]*>(.*?)</div>\s*</div>',
    r'<div[^>]+class="article-body"[^>]*>(.*?)</div>',
    r'<div[^>]+id="content"[^>]*>(.*?)</div>',
)


def extract_body(html: str) -> tuple[str, str]:
    for pattern in SELECTORS:
        match = re.search(pattern, html or "", flags=re.S | re.I)
        if match:
            text = html_to_text(match.group(1))
            if len(text) >= 120:
                return text, "selector"
    text = html_to_text(html)
    return text, "fallback"


def main() -> int:
    parser = argparse.ArgumentParser(description="东财新闻正文采集探测")
    parser.add_argument("--max-articles", type=int, default=MAX_ARTICLES)
    parser.add_argument("--out", default="data/raw/news_body_probe.json")
    args = parser.parse_args()

    settings = bootstrap()
    client = EastMoneyNewsClient()
    started = time.monotonic()

    result: dict[str, Any] = {
        "probe_at": now_utc_iso(),
        "limits": {
            "max_requests": client.max_requests,
            "interval_range_s": [settings.news_min_interval, settings.news_max_interval],
            "failure_threshold": client.breaker.failure_threshold,
            "no_retry": True,
        },
        "list": {},
        "articles": [],
        "breaker": {},
        "status": "ok",
    }

    # 1) 一页列表（拿到正文 URL）
    urls: list[tuple[str, str]] = []
    try:
        items = client.fetch_page(1, page_size=30)
        result["list"] = {"status": "ok", "items": len(items), "requests_used": client.request_count}
        for item in items:
            url = str(item.get("source_url") or "")
            if url.startswith("http") and "eastmoney.com" in url:
                urls.append((url, str(item.get("title") or "")))
            if len(urls) >= args.max_articles:
                break
    except (BlockedError, RateLimitedError, NetworkError, DailyLimitExceeded, CircuitOpenError) as exc:
        result["list"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300],
                          "requests_used": client.request_count}
        result["status"] = "stopped_at_list"
        result["breaker"] = client.breaker.snapshot()

    # 2) 逐篇抓正文（串行；任何一次失败立即停）
    for url, title in urls:
        record: dict[str, Any] = {"url": url, "title": title[:60], "status": "pending"}
        try:
            response = client._request(url)
            raw = response.content or b""
            html = response.text or ""
            text, extractor = extract_body(html)
            record.update(
                {
                    "status": "ok",
                    "http_status": response.status_code,
                    "encoding_declared": response.encoding,
                    "encoding_apparent": getattr(response, "apparent_encoding", None),
                    "content_bytes": len(raw),
                    "text_chars": len(text),
                    "extractor": extractor,
                    "text_head": text[:120],
                    "non_utf8_suspect": bool(re.search(r"[\ufffd]", text)),
                }
            )
        except (BlockedError, RateLimitedError, NetworkError, DailyLimitExceeded, CircuitOpenError) as exc:
            record.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]})
            result["articles"].append(record)
            result["status"] = "breaker_triggered"
            break  # 立即熔断停止，不重试
        result["articles"].append(record)

    ok = [a for a in result["articles"] if a.get("status") == "ok"]
    selector_hits = [a for a in ok if a.get("extractor") == "selector"]
    chars = [a["text_chars"] for a in ok]

    result["summary"] = {
        "articles_attempted": len(result["articles"]),
        "articles_ok": len(ok),
        "success_rate": round(len(ok) / max(len(result["articles"]), 1), 4),
        "selector_hits": len(selector_hits),
        "selector_rate": round(len(selector_hits) / max(len(ok), 1), 4),
        "median_chars": sorted(chars)[len(chars) // 2] if chars else 0,
        "min_chars": min(chars) if chars else 0,
        "encodings": sorted({str(a.get("encoding_declared")) for a in ok}),
        "garbled": sum(1 for a in ok if a.get("non_utf8_suspect")),
        "requests_used": client.request_count,
        "elapsed_s": round(time.monotonic() - started, 2),
        "breaker_state": client.breaker.state,
        "breaker_triggered": client.breaker.state != "closed",
    }
    result["breaker"] = client.breaker.snapshot()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=" * 74)
    print(f"[probe] 状态      : {result['status']}")
    print(f"[probe] 请求次数  : {client.request_count} / {client.max_requests}")
    print(f"[probe] 正文成功  : {len(ok)}/{len(result['articles'])}  选择器命中 {len(selector_hits)}")
    print(f"[probe] 正文字数  : 中位数 {result['summary']['median_chars']}（最小 {result['summary']['min_chars']}）")
    print(f"[probe] 编码      : {result['summary']['encodings']}  乱码 {result['summary']['garbled']}")
    print(f"[probe] 熔断      : {result['summary']['breaker_state']}")
    print(f"[probe] 结果      : {out.resolve()}")
    print("=" * 74)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
