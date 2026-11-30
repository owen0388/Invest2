"""新闻 → 板块链接测试（只做词典命中与计数，不做任何打分）。"""

from __future__ import annotations

import pandas as pd

from app.db.lake import upsert_dimension
from app.db.sqlite import session_scope
from app.research.news_signal import build_news_board_signal


def _seed_instruments() -> None:
    from app.db.models import InstrumentMaster

    with session_scope() as session:
        for code, name in (("600000.SH", "浦发银行"), ("600519.SH", "贵州茅台")):
            session.add(
                InstrumentMaster(
                    instrument_id=f"stock:SSE:{code[:6]}",
                    instrument_type="stock",
                    exchange="SSE",
                    symbol=code[:6],
                    name=name,
                    provider="tushare",
                    provider_code=code,
                    source="test",
                )
            )


def _seed_members() -> None:
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600519.SH"],
            "l1_code": ["801780.SI", "801120.SI"],
            "l1_name": ["银行", "食品饮料"],
            "name": ["浦发银行", "贵州茅台"],
            "in_date": ["2019-01-02", "2019-01-02"],
            "out_date": [None, None],
            "is_new": ["Y", "Y"],
            "year": [0, 0],
            "instrument_id": ["stock:SSE:600000", "stock:SSE:600519"],
            "source": ["test", "test"],
            "fetched_at": ["2026-01-01T00:00:00Z"] * 2,
        }
    )
    upsert_dimension(frame, "normalized", "sw_member_raw", pk=("ts_code",), source="test")


def _seed_news() -> None:
    from app.db.models import NewsArticle

    with session_scope() as session:
        session.add(
            NewsArticle(
                news_id="n1",
                title="浦发银行发布三季报，营收同比增长",
                source="eastmoney",
                source_url="http://example.com/1",
                published_at="2026-11-24T10:00:00+08:00",
                event_time="2026-11-24T10:00:00+08:00",
                content_hash="h1",
                summary="浦发银行营收增长。",
            )
        )
        session.add(
            NewsArticle(
                news_id="n2",
                title="白酒板块回调，贵州茅台小幅下跌",
                source="eastmoney",
                source_url="http://example.com/2",
                published_at="2026-11-24T11:00:00+08:00",
                event_time="2026-11-24T11:00:00+08:00",
                content_hash="h2",
                summary="贵州茅台下跌。",
            )
        )


class TestNewsBoardSignal:
    def test_links_stocks_to_sw_boards(self, p1_env):
        _seed_instruments()
        _seed_members()
        _seed_news()
        result = build_news_board_signal(collect=False)
        assert result["status"] == "ok"
        assert result["linked_articles"] == 2
        assert result["rows"] >= 2

        from app.db.lake import read_dataset

        df = read_dataset("news_board_signal", "research", date_col="trade_date")
        boards = set(df["board_id"])
        assert "sw:801780.SI" in boards and "sw:801120.SI" in boards
        assert (df["news_count"] >= 1).all()

    def test_output_has_no_scoring_columns(self, p1_env):
        _seed_instruments()
        _seed_members()
        _seed_news()
        build_news_board_signal(collect=False)
        from app.db.lake import read_dataset

        df = read_dataset("news_board_signal", "research", date_col="trade_date")
        forbidden = {"sentiment", "score", "importance", "impact", "confidence", "weight"}
        assert forbidden.isdisjoint(set(df.columns)), "P2 禁止任何情绪/重要性/权重字段"

    def test_rerun_is_idempotent(self, p1_env):
        _seed_instruments()
        _seed_members()
        _seed_news()
        build_news_board_signal(collect=False)
        from app.db.lake import read_dataset

        first = read_dataset("news_board_signal", "research", date_col="trade_date")
        build_news_board_signal(collect=False)
        second = read_dataset("news_board_signal", "research", date_col="trade_date")
        assert len(first) == len(second)
        assert set(first["news_ids"]) == set(second["news_ids"])

    def test_news_without_match_is_ignored(self, p1_env):
        _seed_instruments()
        _seed_members()
        from app.db.models import NewsArticle

        with session_scope() as session:
            session.add(
                NewsArticle(
                    news_id="n3",
                    title="今日天气晴好，适合出游",
                    source="eastmoney",
                    source_url="http://example.com/3",
                    published_at="2026-11-24T12:00:00+08:00",
                    event_time="2026-11-24T12:00:00+08:00",
                    content_hash="h3",
                )
            )
        result = build_news_board_signal(collect=False)
        assert result["status"] == "no_link"
