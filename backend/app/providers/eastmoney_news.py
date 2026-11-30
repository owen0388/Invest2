"""东方财富公开新闻「温和采集」客户端。

合规红线（P0 指令第 2 节）——任何改动都不得突破：

1. **只读公开列表页**：仅访问 ``finance.eastmoney.com`` 公开资讯列表 JSON 接口
   （``np-listapi`` 为主、``newsapi`` 快讯为兜底），不抓详情页、不批量翻页；
2. **串行并发=1**：单线程、单连接，禁止多线程/异步并发；
3. **主动限速**：同域名相邻请求之间随机休眠 3~5 秒，另有每日请求上限
   （原型默认 10 次）；
4. **禁止绕过反爬**：不轮换 UA/代理/IP，不破解验证码；一旦遇到 403 / 429 /
   验证码 / 超时，**立即熔断本次任务**并按指数退避记录状态；
5. **增量去重**：``news_id`` + ``source_url`` + ``content_hash`` 三把锁；
6. **不作主行情源**：仅用于新闻线索，行情一律以 Tushare 为准。
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import requests
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.repositories import IngestionRunRepository, NewsRepository
from ..schemas.news import NewsCandidate, NewsInsertStatus, compute_content_hash, normalize_text
from .base import (
    BlockedError,
    CircuitBreaker,
    CircuitOpenError,
    NetworkError,
    ProviderError,
    RateLimitedError,
)

logger = get_logger(__name__)

SOURCE_NAME = "eastmoney"
DOMAIN = "https://finance.eastmoney.com/"

CAPTCHA_HINTS = (
    "验证码",
    "captcha",
    "安全验证",
    "人机验证",
    "访问过于频繁",
    "拒绝访问",
    "Forbidden",
    "请输入验证码",
)


class DailyLimitExceeded(ProviderError):
    """触及每日请求上限——属于设计内保护，不是故障。"""


@dataclass
class NewsCollectResult:
    endpoint: str = ""
    requests_made: int = 0
    http_success: int = 0
    http_failures: int = 0
    items_parsed: int = 0
    inserted: int = 0
    duplicates: int = 0
    duplicate_breakdown: dict[str, int] = field(default_factory=dict)
    field_completeness: dict[str, float] = field(default_factory=dict)
    matched_entities: int = 0
    match_examples: list[dict[str, Any]] = field(default_factory=list)
    elapsed_s: float = 0.0
    intervals: list[float] = field(default_factory=list)
    triggered_breaker: bool = False
    breaker: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    errors: list[str] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": now_utc_iso(),
            "source": SOURCE_NAME,
            "endpoint": self.endpoint,
            "status": self.status,
            "requests_made": self.requests_made,
            "http_success": self.http_success,
            "http_failures": self.http_failures,
            "items_parsed": self.items_parsed,
            "items_inserted": self.inserted,
            "duplicates": self.duplicates,
            "duplicate_breakdown": self.duplicate_breakdown,
            "duplicate_rate": round(self.duplicates / self.items_parsed, 4) if self.items_parsed else 0.0,
            "field_completeness": self.field_completeness,
            "entity_linking": {
                "matched": self.matched_entities,
                "examples": self.match_examples,
            },
            "elapsed_s": round(self.elapsed_s, 2),
            "intervals_s": [round(x, 2) for x in self.intervals],
            "triggered_breaker": self.triggered_breaker,
            "breaker": self.breaker,
            "errors": self.errors,
            "pages": self.pages,
        }


class EastMoneyNewsClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session: requests.Session | None = None,
        breaker: CircuitBreaker | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        rand_fn: Callable[[float, float], float] = random.uniform,
        clock: Callable[[], float] = time.time,
        max_requests: int | None = None,
    ):
        self.settings = settings or get_settings()
        self._session = session or requests.Session()
        self._session.trust_env = self.settings.http_trust_env
        self._session.headers.update(
            {
                "User-Agent": self.settings.http_user_agent,
                "Referer": DOMAIN,
                "Accept": "application/json, text/plain, */*",
                # 明确不接受任何压缩编码歧义，避免解析层引入额外分支
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        self.breaker = breaker or CircuitBreaker(
            name="eastmoney_news",
            base_backoff=self.settings.news_breaker_base_backoff,
            max_backoff=self.settings.news_breaker_max_backoff,
            failure_threshold=self.settings.news_breaker_failure_threshold,
            state_path=self.settings.circuit_state_path,
        )
        self._sleep = sleep_fn
        self._rand = rand_fn
        self._clock = clock
        self._last_request_at: float | None = None
        self.max_requests = max_requests or self.settings.news_daily_request_limit
        self.request_count = 0
        self._sentinel_min = self.settings.news_min_interval
        self._sentinel_max = self.settings.news_max_interval

    # ------------------------------------------------------------------ 请求层
    def _throttle(self) -> None:
        if self._last_request_at is None:
            return
        low, high = self._sentinel_min, max(self._sentinel_max, self._sentinel_min)
        interval = self._rand(low, high) if high > low else low
        elapsed = self._clock() - self._last_request_at
        wait = interval - elapsed
        if wait > 0:
            self._sleep(wait)
        self._record_interval(self._clock() - self._last_request_at)

    def _record_interval(self, value: float) -> None:
        if not hasattr(self, "_intervals"):
            self._intervals: list[float] = []
        self._intervals.append(value)

    @property
    def intervals(self) -> list[float]:
        return list(getattr(self, "_intervals", []))

    def _request(self, url: str) -> requests.Response:
        if self.request_count >= self.max_requests:
            raise DailyLimitExceeded(f"daily request limit reached: {self.max_requests}")

        self.breaker.allow()  # 开路则直接抛 CircuitOpenError
        self._throttle()
        self.request_count += 1
        self._last_request_at = self._clock()

        try:
            response = self._session.get(url, timeout=self.settings.news_timeout)
        except requests.Timeout as exc:
            self.breaker.record_failure(f"timeout: {url}", fatal=True)
            raise NetworkError(f"timeout: {url}") from exc
        except requests.RequestException as exc:
            self.breaker.record_failure(f"network error: {exc}", fatal=True)
            raise NetworkError(f"network error: {exc}") from exc

        status = response.status_code
        if status in (403, 429):
            self.breaker.record_failure(f"http {status}", fatal=True)
            text_head = (getattr(response, "text", "") or "")[:200]
            raise (BlockedError if status == 403 else RateLimitedError)(
                f"HTTP {status} from {url}: {text_head}", http_status=status
            )
        if status >= 500:
            self.breaker.record_failure(f"http {status}", fatal=True)
            raise NetworkError(f"HTTP {status} from {url}", http_status=status)
        if status != 200:
            self.breaker.record_failure(f"http {status}", fatal=True)
            raise BlockedError(f"unexpected HTTP {status} from {url}", http_status=status)

        body = getattr(response, "text", "") or ""
        if any(hint.lower() in body.lower() for hint in CAPTCHA_HINTS):
            self.breaker.record_failure("captcha/challenge detected", fatal=True)
            raise BlockedError("captcha or access challenge detected in response body", http_status=status)

        return response

    # ------------------------------------------------------------------ 解析层
    def fetch_page(self, page: int = 1, page_size: int | None = None) -> list[dict[str, Any]]:
        """拉取一页列表并解析为统一字典；失败按熔断语义上抛。"""
        page_size = page_size or self.settings.news_page_size
        url = (
            f"{self.settings.news_list_api}?client=web&biz=web_news_col&column=345&order=1"
            f"&needInteractData=0&page_index={page}&page_size={page_size}"
            f"&fields=code,showTime,title,mediaName,summary,url,uniqueUrl,type"
            f"&req_trace={int(self._clock() * 1000)}"
        )
        try:
            response = self._request(url)
            payload = response.json()
            items = self._parse_listapi(payload)
            if items:
                self.breaker.record_success()
                return items
            logger.warning("listapi returned no items, falling back to kuaixun endpoint")
        except ValueError as exc:
            # 只有「响应解析不了」才降级到备用端点；403/429/超时/验证码一律立即停手，
            # 换端点继续打同一域名等于变相绕过反爬，红线不允许。
            logger.warning("primary endpoint payload unparsable (%s), trying fallback", exc)

        fallback = self.settings.news_fallback_api.format(page_size=page_size, page=page)
        response = self._request(fallback)
        items = self._parse_kuaixun(response.text)
        self.breaker.record_success()
        return items

    @staticmethod
    def _parse_listapi(payload: dict[str, Any]) -> list[dict[str, Any]]:
        data = (payload or {}).get("data") or {}
        rows = data.get("list") or []
        parsed: list[dict[str, Any]] = []
        for row in rows:
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            unique_url = str(row.get("uniqueUrl") or row.get("url") or "").strip()
            news_id = str(row.get("code") or "").strip() or compute_content_hash(title, unique_url)[:24]
            parsed.append(
                {
                    "news_id": news_id,
                    "title": title,
                    "summary": str(row.get("summary") or "").strip() or None,
                    "source_url": unique_url,
                    "published_at": row.get("showTime"),
                    "media": str(row.get("mediaName") or "").strip(),
                }
            )
        return parsed

    @staticmethod
    def _parse_kuaixun(text: str) -> list[dict[str, Any]]:
        """解析 ``var ajaxResult={...};`` 形式的快讯响应。"""
        match = re.search(r"\{.*\}", text or "", re.S)
        if not match:
            return []
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
        rows = payload.get("LivesList") or []
        parsed: list[dict[str, Any]] = []
        for row in rows:
            title = str(row.get("title") or row.get("simtitle") or "").strip()
            if not title:
                continue
            unique_url = str(row.get("url_unique") or row.get("url_w") or "").strip()
            news_id = str(row.get("id") or row.get("newsid") or "").strip() or compute_content_hash(
                title, unique_url
            )[:24]
            parsed.append(
                {
                    "news_id": news_id,
                    "title": title,
                    "summary": str(row.get("digest") or "").strip() or None,
                    "source_url": unique_url,
                    "published_at": row.get("showtime") or row.get("showTime"),
                    "media": "东方财富快讯",
                }
            )
        return parsed

    # ------------------------------------------------------------------ 构造层
    def build_candidate(self, item: dict[str, Any], linker: Any | None = None) -> tuple[NewsCandidate, dict | None]:
        """把解析后的列表项转成 ``NewsCandidate``，可选做实体链接。"""
        candidate = NewsCandidate(
            news_id=item["news_id"],
            title=item["title"],
            source=SOURCE_NAME,
            source_url=item["source_url"],
            published_at=item["published_at"],
            summary=item["summary"],
            evidence_level="media",
        )
        linked = None
        if linker is not None:
            linked = linker.link(candidate.title, candidate.summary)
            candidate.related_stock = linked["stocks"]
            candidate.related_sector = linked["sectors"]
            candidate.related_theme = linked["themes"]
        return candidate, linked

    # ------------------------------------------------------------------ 采集层
    def collect(
        self,
        session: Session,
        *,
        max_pages: int | None = None,
        linker: Any | None = None,
        daily_budget: int | None = None,
    ) -> NewsCollectResult:
        """最小增量采集：拉取最新 1~2 页，入库去重，全程留痕。

        ``daily_budget``：当日剩余可用请求数（由 ``ingestion_runs`` 累计得出），
        与实例 ``max_requests`` 取小值，确保跨进程也不会超限。
        """
        settings = self.settings
        max_pages = max_pages or settings.news_max_pages
        news_repo = NewsRepository(session)
        run_repo = IngestionRunRepository(session)
        result = NewsCollectResult(endpoint=settings.news_list_api)
        started = time.monotonic()

        if daily_budget is not None:
            self.max_requests = max(0, min(self.max_requests, daily_budget))
        run_id = run_repo.start(
            SOURCE_NAME,
            endpoint=settings.news_list_api,
            notes={"max_pages": max_pages, "daily_budget": daily_budget, "page_size": settings.news_page_size},
        )

        async_pages: list[dict[str, Any]] = []
        try:
            for page in range(1, max_pages + 1):
                items = self.fetch_page(page, settings.news_page_size)
                result.http_success += 1
                result.items_parsed += len(items)
                self._dump_raw_page(page, items)
                async_pages.append({"page": page, "items": len(items), "sample_titles": [i["title"][:40] for i in items[:3]]})

                for item in items:
                    candidate, linked = self.build_candidate(item, linker)
                    if linked and (linked["stocks"] or linked["sectors"]):
                        result.matched_entities += 1
                        if len(result.match_examples) < 5:
                            result.match_examples.append(
                                {"title": candidate.title[:60], **linked, "instrument_ids": linked["instrument_ids"][:5]}
                            )
                    status = news_repo.insert(candidate)
                    result.duplicate_breakdown[status.value] = (
                        result.duplicate_breakdown.get(status.value, 0) + 1
                    )
                    if status is NewsInsertStatus.INSERTED:
                        result.inserted += 1
                    else:
                        result.duplicates += 1

            result.status = "ok"
        except DailyLimitExceeded as exc:
            result.status = "daily_limit_reached"
            result.errors.append(str(exc))
            logger.warning("news collect stopped: %s", exc)
        except CircuitOpenError as exc:
            result.triggered_breaker = True
            result.status = "breaker_open"
            result.errors.append(f"circuit open: {exc}")
            logger.error("news collect refused: %s", exc)
        except BlockedError as exc:
            result.triggered_breaker = True
            result.status = "breaker_open"
            result.errors.append(f"blocked: {exc}")
            logger.error("news collect aborted by circuit breaker: %s", exc)
        except RateLimitedError as exc:
            result.triggered_breaker = True
            result.status = "rate_limited"
            result.errors.append(f"rate limited: {exc}")
        except NetworkError as exc:
            result.triggered_breaker = True
            result.status = "network_error"
            result.errors.append(f"network: {exc}")
        except Exception as exc:  # noqa: BLE001
            result.status = "error"
            result.errors.append(f"{type(exc).__name__}: {exc}")
            logger.exception("news collect failed")
        finally:
            result.elapsed_s = time.monotonic() - started
            result.http_failures = max(0, self.request_count - result.http_success)
            result.requests_made = self.request_count
            result.intervals = self.intervals
            result.breaker = self.breaker.snapshot()
            result.pages = async_pages
            result.field_completeness = self._field_completeness(session)

            run_repo.finish(
                run_id,
                finished_at=now_utc_iso(),
                duration_ms=int(result.elapsed_s * 1000),
                request_count=result.requests_made,
                success_count=result.http_success,
                failure_count=result.http_failures,
                rows_written=result.inserted,
                rate_limited=result.triggered_breaker,
                circuit_state=result.breaker.get("state", "closed"),
                error_type=result.status if result.status != "ok" else None,
                error_message="; ".join(result.errors) or None,
            )
        return result

    def _dump_raw_page(self, page: int, items: list[dict[str, Any]]) -> str | None:
        """把当页原始解析结果落 Layer 1（JSONL），保留 source/fetched_at 血缘。"""
        if not items:
            return None
        fetched_at = now_utc_iso()
        stamp = fetched_at.replace(":", "").replace("-", "")
        path = self.settings.news_raw_dir / f"page_{page}_{stamp}.jsonl"
        try:
            with path.open("w", encoding="utf-8") as handle:
                for item in items:
                    handle.write(
                        json.dumps({"source": SOURCE_NAME, "fetched_at": fetched_at, **item}, ensure_ascii=False)
                        + "\n"
                    )
        except OSError as exc:  # 落盘失败不应中断采集
            logger.warning("raw page dump failed: %s", exc)
            return None
        return str(path)

    def _field_completeness(self, session: Session) -> dict[str, float]:
        from sqlalchemy import func, select

        from ..db.models import NewsArticle

        total = session.scalar(select(func.count()).select_from(NewsArticle)) or 0
        if not total:
            return {}
        checks = {
            "title": NewsArticle.title,
            "source_url": NewsArticle.source_url,
            "published_at": NewsArticle.published_at,
            "summary": NewsArticle.summary,
            "content_hash": NewsArticle.content_hash,
            "fetched_at": NewsArticle.fetched_at,
        }
        ratios: dict[str, float] = {}
        for name, column in checks.items():
            filled = session.scalar(
                select(func.count()).select_from(NewsArticle).where(
                    column.is_not(None), column != "", column != "unknown"
                )
            )
            ratios[name] = round((filled or 0) / total, 4)
        return ratios


def html_to_text(html: str) -> str:
    """极简 HTML 去标签（仅用于摘要清洗，不引入 bs4 依赖）。"""
    text = re.sub(r"<script.*?</script>", " ", html or "", flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_for_dedup(title: str, summary: str | None) -> str:
    return f"{normalize_text(title)}|{normalize_text(summary)}"
