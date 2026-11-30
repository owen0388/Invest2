"""板块催化线索（Layer 3：``data/research/news_board_signal``）。

边界（P2 红线）：**只做实体链接与计数，不做任何情绪、重要性、预测打分**。
采集仍走 P0 的东财温和采集器：串行=1、间隔 3~5 秒、每日上限 10 次、遇 403/429/验证码熔断。

链路：新闻标题/摘要 → ``NewsLinker`` 词典命中个股 → 个股映射到板块（申万 + 中证双标签）
→ 按「交易日 × 板块」聚合出条数与明细（保留 news_id 与原文链接）。
"""

from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import select

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dimension, upsert_year_partition
from ..db.models import NewsArticle
from ..db.sqlite import session_scope
from ..providers.news_linker import NewsLinker
from .members import csi_members_asof, csi_weight_frames

logger = get_logger(__name__)

DATASET = "news_board_signal"


def _stock_to_boards() -> pd.DataFrame:
    """构造 ts_code -> board_id 的双标签映射（申万当期 + 中证最近截面）。"""
    rows: list[dict[str, str]] = []

    member = read_dimension("sw_member_raw")
    if not member.empty:
        for ts_code, l1_code in zip(member["ts_code"].astype(str), member["l1_code"].astype(str)):
            if l1_code and l1_code != "nan":
                rows.append({"ts_code": ts_code, "board_id": f"sw:{l1_code}", "caliber": "sw"})

    weights = csi_weight_frames()
    if not weights.empty:
        latest = weights["trade_date"].max()
        snap = weights[weights["trade_date"] == latest]
        for ts_code, board_id in zip(snap["con_code"].astype(str), snap["board_id"].astype(str)):
            rows.append({"ts_code": ts_code, "board_id": board_id, "caliber": "csi"})

    df = pd.DataFrame(rows)
    return df.drop_duplicates() if not df.empty else pd.DataFrame(columns=["ts_code", "board_id", "caliber"])


def _ts_code_by_name() -> dict[str, str]:
    from ..db.models import InstrumentMaster

    with session_scope() as session:
        rows = session.execute(select(InstrumentMaster.name, InstrumentMaster.provider_code)).all()
    return {str(name): str(code) for name, code in rows if name and code}


def collect_news(max_pages: int = 2) -> dict[str, Any]:
    """复用 P0 采集器（受原有频控与熔断约束）。"""
    from ..providers.eastmoney_news import EastMoneyNewsClient

    with session_scope() as session:
        from ..db.repositories import IngestionRunRepository

        used = IngestionRunRepository(session).requests_today("eastmoney")
        from ..core.config import get_settings

        budget = max(0, get_settings().news_daily_request_limit - used)
        if budget < 1:
            return {"status": "budget_exhausted", "used_today": used}
        client = EastMoneyNewsClient()
        linker = NewsLinker.from_session(session)
        result = client.collect(session, max_pages=max_pages, linker=linker, daily_budget=budget)
        return result.to_dict()


def build_news_board_signal(collect: bool = False, max_pages: int = 2) -> dict[str, Any]:
    collect_info: dict[str, Any] = {"status": "skipped"}
    if collect:
        try:
            collect_info = collect_news(max_pages=max_pages)
        except Exception as exc:  # noqa: BLE001 - 采集失败不应阻断研究层
            collect_info = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
            logger.warning("news collect failed: %s", exc)

    with session_scope() as session:
        articles = session.execute(
            select(
                NewsArticle.news_id, NewsArticle.title, NewsArticle.summary,
                NewsArticle.published_at, NewsArticle.source_url,
            )
        ).all()
        linker = NewsLinker.from_session(session)

    if not articles:
        return {"status": "no_news", "collect": collect_info}

    name_to_code = _ts_code_by_name()
    stock_boards = _stock_to_boards()

    records: list[dict[str, Any]] = []
    linked_articles = 0
    for news_id, title, summary, published_at, url in articles:
        linked = linker.link(title, summary)
        codes = {name_to_code[name] for name in linked["stocks"] if name in name_to_code}
        if not codes:
            continue
        boards = stock_boards[stock_boards["ts_code"].isin(codes)]
        if boards.empty:
            continue
        linked_articles += 1
        day = str(published_at)[:10] if published_at else "unknown"
        for board_id in boards["board_id"].unique():
            records.append(
                {
                    "trade_date": day,
                    "board_id": board_id,
                    "news_id": news_id,
                    "title": title,
                    "source_url": url,
                    "matched_stocks": ",".join(sorted(codes)),
                    "matched_count": len(codes),
                }
            )

    if not records:
        return {"status": "no_link", "collect": collect_info, "articles": len(articles)}

    detail = pd.DataFrame(records)
    agg = (
        detail.groupby(["trade_date", "board_id"], as_index=False)
        .agg(
            news_count=("news_id", "nunique"),
            news_ids=("news_id", lambda s: ",".join(sorted(set(s)))),
            titles=("title", lambda s: " | ".join(list(dict.fromkeys(s))[:5])),
            matched_stock_count=("matched_stocks", lambda s: len({x for v in s for x in str(v).split(",") if x})),
        )
    )
    agg["caliber"] = agg["board_id"].str.split(":").str[0]
    agg["year"] = agg["trade_date"].str[:4].astype(int)
    agg["source"] = "eastmoney+eastmoney.linker"
    agg["fetched_at"] = now_utc_iso()

    upsert_year_partition(
        agg, "research", DATASET, pk=("trade_date", "board_id"), source="p2.news_signal"
    )
    return {
        "status": "ok",
        "articles": len(articles),
        "linked_articles": linked_articles,
        "rows": int(len(agg)),
        "boards": int(agg["board_id"].nunique()),
        "dates": int(agg["trade_date"].nunique()),
        "first_date": str(agg["trade_date"].min()),
        "last_date": str(agg["trade_date"].max()),
        "collect": collect_info,
    }
