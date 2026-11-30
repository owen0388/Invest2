"""研究层公共口径：统一「最近已发布交易日」。

P2 收尾时发现 ``board_trend`` 末日 2026-11-25、``board_breadth`` 末日 2026-11-24：

* ``board_trend`` 的价格来自官方指数日线（``index_daily`` / ``sw_daily``），指数端
  有时比个股端早一天更新；
* ``board_breadth`` 的个股价格来自 ``stock_daily_bwd``，只能到个股行情已发布的那天。

两者刷新的锚点不同，就会出现「趋势比广度多一天」。P3 起统一锚定：**以个股行情的最后
已发布交易日为准**，因为广度与超额收益都必须有个股数据才能算，个股端是真正的约束条件。
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache

from ..db.lake import dataset_stats

# 锚点数据集：个股日线是「市场数据是否已发布」的硬约束
ANCHOR_DATASET = "stock_daily"


@lru_cache(maxsize=8)
def _last_date(dataset: str, date_col: str) -> str:
    stats = dataset_stats(dataset, "normalized", date_col)
    return str(stats.get("last_date") or "unknown")


def latest_published_date() -> str:
    """全市场「最近已发布交易日」——研究层所有时间序列的统一上限。"""
    return _last_date(ANCHOR_DATASET, "trade_date")


def default_end_iso(years_ahead: int = 1) -> str:
    """``YYYY-12-31``（当年 + N 年）：替代写死的 ``2026-12-31``。

    写死会在跨年后把区间静默截断到上年末，研究层「跑完但零新增」。
    """
    return f"{date.today().year + years_ahead}-12-31"


def clamp_end(end: str | None) -> str | None:
    """把调用方给的 end 收敛到已发布交易日，禁止把未来日历日写进研究层。"""
    published = latest_published_date()
    if published in ("unknown", ""):
        return end
    if end is None:
        return published
    return min(end, published)


def clear_cache() -> None:
    """测试用：数据刷新后需要重新读取末日。"""
    _last_date.cache_clear()
