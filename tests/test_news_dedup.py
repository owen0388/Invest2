"""新闻去重（三把锁）与时间归一化测试。"""

from __future__ import annotations

from app.core.timeutil import UNKNOWN, normalize_time
from app.db.repositories import NewsRepository
from app.schemas.news import NewsCandidate, NewsInsertStatus, compute_content_hash, normalize_text


def _candidate(**overrides) -> NewsCandidate:
    base = dict(
        news_id="202611253939394561",
        title="沪指下跌1.01% 渔业、零售板块走强",
        source="eastmoney",
        source_url="http://finance.eastmoney.com/a/202611253939394561.html",
        published_at="2026-11-25 11:30:08",
        summary="两市半日合计成交7631亿。",
    )
    base.update(overrides)
    return NewsCandidate(**base)


class TestContentHash:
    def test_stable_across_whitespace_and_fullwidth(self):
        a = compute_content_hash("沪指 下跌 1.01%", "成交额 7631 亿")
        b = compute_content_hash(" 沪指　下跌 1.01% \n", "成交额   7631 亿 ")
        assert a == b

    def test_differs_on_content(self):
        assert compute_content_hash("标题A", "正文") != compute_content_hash("标题B", "正文")

    def test_title_only_still_hashes(self):
        assert len(compute_content_hash("只有标题", None)) == 64

    def test_normalize_text_lowercases_ascii_only(self):
        assert normalize_text("ABC 你好") == "abc 你好"


class TestNewsDedup:
    def test_same_news_id_is_skipped(self, session):
        repo = NewsRepository(session)
        assert repo.insert(_candidate()) is NewsInsertStatus.INSERTED
        assert repo.insert(_candidate()) is NewsInsertStatus.DUPLICATE_ID
        session.flush()
        assert repo.count() == 1

    def test_same_url_different_id_is_duplicate_url(self, session):
        repo = NewsRepository(session)
        repo.insert(_candidate())
        dup = _candidate(news_id="other-id", title="改过的标题")
        assert repo.insert(dup) is NewsInsertStatus.DUPLICATE_URL
        session.flush()
        assert repo.count() == 1

    def test_repost_same_content_is_grouped(self, session):
        repo = NewsRepository(session)
        repo.insert(_candidate())
        repost = _candidate(
            news_id="repost-1",
            source_url="http://other.example.com/a/1.html",
        )
        assert repo.insert(repost) is NewsInsertStatus.DUPLICATE_HASH
        session.flush()
        assert repo.count() == 2

        from app.db.models import NewsArticle
        from sqlalchemy import select

        rows = session.scalars(select(NewsArticle)).all()
        groups = {row.duplicate_group_id for row in rows}
        assert len(groups) == 1 and None not in groups
        assert groups.pop() == "202611253939394561"

    def test_different_content_inserted(self, session):
        repo = NewsRepository(session)
        repo.insert(_candidate())
        other = _candidate(
            news_id="another",
            title="完全不同的新闻",
            source_url="http://finance.eastmoney.com/a/another.html",
            summary="另一段正文",
        )
        assert repo.insert(other) is NewsInsertStatus.INSERTED
        session.flush()
        assert repo.count() == 2

    def test_related_fields_persisted(self, session):
        repo = NewsRepository(session)
        repo.insert(_candidate(related_stock=["600000"], related_sector=["银行"]))
        session.flush()
        from app.db.models import NewsArticle

        row = session.get(NewsArticle, "202611253939394561")
        assert row.related_stock == "600000"
        assert row.related_sector == "银行"
        assert row.evidence_level == "media"


class TestTimeNormalization:
    def test_eastmoney_time_gets_cn_offset(self):
        assert normalize_time("2026-11-25 11:30:08") == "2026-11-25T11:30:08+08:00"

    def test_compact_date(self):
        assert normalize_time("20260930") == "2026-09-30"

    def test_unknown_values(self):
        for value in (None, "", "unknown", "None"):
            assert normalize_time(value) == UNKNOWN

    def test_event_time_falls_back_to_published(self):
        candidate = _candidate()
        assert candidate.event_time == candidate.published_at
