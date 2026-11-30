"""官方公告 / 政策源适配器预留（P0 只定契约，不实现抓取）。

为何 P0 不抓：这些站点属于「最高优先级证据源」，但抓取规则、字段结构、更新
频率差异大，且必须严格遵守 robots/频控。P0 的目标是先确保**接口形状统一**，
P3 再逐个落地实现，避免现在写一堆半成品爬虫。

统一契约：所有适配器输入「标的 + 时间窗」，输出标准化 ``AnnouncementItem``，
字段与 ``news_articles`` 对齐，便于后续合并入库。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..core.timeutil import UNKNOWN


@dataclass
class AnnouncementItem:
    announcement_id: str
    title: str
    source: str
    source_url: str
    published_at: str = UNKNOWN
    instrument_id: str | None = None
    category: str = "unknown"
    evidence_level: str = "official"  # 官方公告优先级高于媒体
    raw: dict[str, Any] = field(default_factory=dict)


class AnnouncementSourceAdapter(ABC):
    """官方源适配器基类。"""

    name: str = "unknown"
    base_url: str = ""
    # 接入时必须遵守的约束（写死在代码里，避免后人「顺手放开」）
    min_interval_seconds: float = 5.0
    max_requests_per_day: int = 50
    requires_robots_check: bool = True

    @abstractmethod
    def list_announcements(
        self,
        *,
        instrument_id: str | None = None,
        start: date | None = None,
        end: date | None = None,
        limit: int = 50,
    ) -> list[AnnouncementItem]:
        """返回时间窗内的公告列表（必须按发布时间倒序）。"""

    def health_check(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "base_url": self.base_url,
            "implemented": False,
            "min_interval_seconds": self.min_interval_seconds,
            "max_requests_per_day": self.max_requests_per_day,
        }


class CninfoAnnouncementAdapter(AnnouncementSourceAdapter):
    """巨潮资讯网（cninfo.com.cn）——上市公司公告原文，P3 实现。

    规划：走 ``/new/hisAnnouncement/query`` 公开查询接口，按 ``stock``+日期区间
    分页拉取，附件 PDF 落 Layer 1 Raw，正文抽取后写 Layer 2。
    """

    name = "cninfo"
    base_url = "https://www.cninfo.com.cn"

    def list_announcements(self, **kwargs: Any) -> list[AnnouncementItem]:  # noqa: ARG002
        raise NotImplementedError("P0 仅预留契约；实现计划见 docs/P0_DESIGN.md 第 6 节")


class ExchangeAnnouncementAdapter(AnnouncementSourceAdapter):
    """沪深北交易所公告与监管信息（sse/szse/bse），P3 实现。"""

    name = "exchange"
    base_url = "https://www.sse.com.cn"

    def list_announcements(self, **kwargs: Any) -> list[AnnouncementItem]:  # noqa: ARG002
        raise NotImplementedError("P0 仅预留契约；实现计划见 docs/P0_DESIGN.md 第 6 节")


class GovPolicyAdapter(AnnouncementSourceAdapter):
    """政府及产业部门政策/统计数据（发改委、工信部、统计局等），P3 实现。"""

    name = "gov_policy"
    base_url = "https://www.gov.cn"

    def list_announcements(self, **kwargs: Any) -> list[AnnouncementItem]:  # noqa: ARG002
        raise NotImplementedError("P0 仅预留契约；实现计划见 docs/P0_DESIGN.md 第 6 节")


ADAPTER_REGISTRY: dict[str, type[AnnouncementSourceAdapter]] = {
    "cninfo": CninfoAnnouncementAdapter,
    "exchange": ExchangeAnnouncementAdapter,
    "gov_policy": GovPolicyAdapter,
}


def adapter_status() -> list[dict[str, Any]]:
    return [cls().health_check() for cls in ADAPTER_REGISTRY.values()]
