"""巨潮资讯（Cninfo）免费公开公告接口客户端。

仅按需拉取核心关注池（产业链核心股）近 60 日官方公告，不做全市场爬取。
按确定性关键词分类打标（业绩 / 订单合同 / 产能扩建 / 回购增持 / 减持风险 / 监管问询），
严禁情绪打分或买卖建议，附官方原文 PDF 链接供人工核验。
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import requests

from ..core.logging import get_logger

logger = get_logger(__name__)

ORG_LIST_URL = "http://www.cninfo.com.cn/new/data/szse_stock.json"
QUERY_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
PDF_BASE = "https://static.cninfo.com.cn/"

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "X-Requested-With": "XMLHttpRequest",
}

# 纯程序性低信息噪音标题（过滤掉以保持证据时间轴干净）
_NOISE_RE = re.compile(
    r"(法律意见书|独立董事|公司章程|议事规则|会议通知|会议决议公告|核查意见|持续督导|"
    r"保荐机构|签字会计师|网上路演|募集资金专户|理财产品|闲置募集资金|证券事务代表|"
    r"董事辞职|监事会决议|董事会决议|股东大会决议|股东会决议|英文版|摘要$)"
)

# 确定性客观事件分类（顺序即优先级）
_CATEGORIES: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("监管问询", re.compile(r"(问询函|监管函|警示函|立案|行政处罚|纪律处分|关注函|诉讼|仲裁)"), True),
    ("减持风险", re.compile(r"(减持|质押|冻结|轮候冻结|违约)"), True),
    ("业绩", re.compile(r"(业绩预告|业绩快报|年度报告|半年度报告|季度报告|主要经营数据|产销快报|销量快报)"), False),
    ("订单合同", re.compile(r"(重大合同|中标|定点|订单|战略合作|框架协议|供货协议|采购协议)"), False),
    ("产能扩建", re.compile(r"(投资建设|项目投资|扩产|产能|向特定对象发行|定增|可转换公司债券|收购|并购|对外投资)"), False),
    ("回购增持", re.compile(r"(回购|增持|股权激励|限制性股票|员工持股|分红|权益分派)"), False),
)

_ORG_CACHE: dict[str, str] | None = None


def load_org_map(session: requests.Session | None = None) -> dict[str, str]:
    """拉取巨潮全市场 code -> orgId 映射（单次轻量 JSON 请求，进程内缓存）。"""
    global _ORG_CACHE
    if _ORG_CACHE is not None:
        return _ORG_CACHE
    sess = session or requests.Session()
    try:
        resp = sess.get(ORG_LIST_URL, headers=_HEADERS, timeout=15)
        resp.raise_for_status()
        items = resp.json().get("stockList") or []
        _ORG_CACHE = {str(x["code"]): str(x["orgId"]) for x in items if x.get("code") and x.get("orgId")}
    except Exception as exc:  # noqa: BLE001
        logger.warning("cninfo org list load failed: %s", exc)
        _ORG_CACHE = {}
    return _ORG_CACHE


def classify_announcement(title: str) -> tuple[str, bool, bool]:
    """返回 ``(category, is_risk, is_noise)``。"""
    clean = re.sub(r"<[^>]+>", "", str(title or "")).strip()
    for cat, pat, is_risk in _CATEGORIES:
        if pat.search(clean):
            return cat, is_risk, False
    if _NOISE_RE.search(clean):
        return "程序性公告", False, True
    return "其他重要", False, False


def _column_plate(ts_code: str) -> tuple[str, str]:
    if ts_code.endswith(".SH"):
        return "sse", "sh"
    if ts_code.endswith(".BJ"):
        return "bj", "bj"
    return "szse", "sz"


def fetch_stock_announcements(
    ts_code: str,
    *,
    org_map: dict[str, str] | None = None,
    days: int = 60,
    page_size: int = 20,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """拉取单只股票近 ``days`` 日的巨潮核心公告（自动过滤纯程序性噪音）。"""
    code6 = ts_code.split(".")[0]
    omap = org_map if org_map is not None else load_org_map(session)
    org_id = omap.get(code6)
    if not org_id:
        return []

    end_d = date.today()
    start_d = end_d - timedelta(days=days)
    col, plate = _column_plate(ts_code)
    sess = session or requests.Session()

    try:
        resp = sess.post(
            QUERY_URL,
            data={
                "stock": f"{code6},{org_id}",
                "tabName": "fulltext",
                "pageSize": page_size,
                "pageNum": 1,
                "column": col,
                "category": "",
                "plate": plate,
                "seDate": f"{start_d.isoformat()}~{end_d.isoformat()}",
                "searchkey": "",
                "secid": "",
                "sortName": "",
                "sortType": "",
                "isHLtitle": "false",
            },
            headers=_HEADERS,
            timeout=12,
        )
        if resp.status_code != 200:
            return []
        anns = resp.json().get("announcements") or []
    except Exception as exc:  # noqa: BLE001
        logger.debug("cninfo fetch failed for %s: %s", ts_code, exc)
        return []

    out: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for a in anns:
        raw_title = re.sub(r"<[^>]+>", "", str(a.get("announcementTitle") or "")).strip()
        if not raw_title or raw_title in seen_titles:
            continue
        cat, is_risk, is_noise = classify_announcement(raw_title)
        if is_noise:
            continue
        seen_titles.add(raw_title)
        ts_ms = a.get("announcementTime")
        if isinstance(ts_ms, (int, float)) and ts_ms > 0:
            ann_date = datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d")
        else:
            ann_date = end_d.isoformat()
        adj = str(a.get("adjunctUrl") or "").lstrip("/")
        pdf_url = f"{PDF_BASE}{adj}" if adj else ""
        out.append({
            "ts_code": ts_code,
            "ann_date": ann_date,
            "title": raw_title,
            "category": cat,
            "is_risk": bool(is_risk),
            "pdf_url": pdf_url,
        })
    return out


def fetch_batch_announcements(
    ts_codes: list[str],
    *,
    days: int = 60,
    sleep_s: float = 0.05,
) -> pd.DataFrame:
    """批量拉取核心股近 ``days`` 日公告，返回规范化 DataFrame。"""
    sess = requests.Session()
    omap = load_org_map(sess)
    rows: list[dict[str, Any]] = []
    for code in ts_codes:
        items = fetch_stock_announcements(code, org_map=omap, days=days, session=sess)
        rows.extend(items)
        if sleep_s > 0:
            time.sleep(sleep_s)
    if not rows:
        return pd.DataFrame(columns=["ts_code", "ann_date", "title", "category", "is_risk", "pdf_url"])
    return pd.DataFrame(rows).sort_values(["ann_date", "ts_code"], ascending=[False, True]).reset_index(drop=True)
