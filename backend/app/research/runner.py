"""Layer 3 统一刷新入口：板块注册 → 成员版本 → 趋势 → 广度 → 催化线索。

设计意图：P2 的产出必须能用**一条命令**重建，避免手工分步导致口径漂移。
每一步都把失败原因写回 JSON，报告脚本只读 JSON，不读人脑。
"""

from __future__ import annotations

import json
from typing import Any

from ..core.config import get_settings
from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir
from .boards import build_board_registry, persist_registry
from .breadth import compute_breadth
from .members import build_member_version
from .monitor import compute_caliber_diff
from .news_signal import build_news_board_signal
from .trend import compute_board_trend

logger = get_logger(__name__)


def refresh_all(
    *,
    start: str = "2020-01-02",
    end: str | None = None,
    with_news: bool = False,
    news_pages: int = 2,
) -> dict[str, Any]:
    settings = get_settings()
    result: dict[str, Any] = {"generated_at": now_utc_iso(), "start": start, "end": end}

    boards = build_board_registry()
    result["boards"] = {
        "total": persist_registry(boards),
        "sw": sum(1 for b in boards if b.caliber == "sw"),
        "csi": sum(1 for b in boards if b.caliber == "csi"),
    }

    result["member_version"] = build_member_version()
    result["trend"] = compute_board_trend(start=start, end=end)
    result["breadth_csi"] = compute_breadth("csi_exact", start=start, end=end)
    result["breadth_sw"] = compute_breadth("sw_upper_bound", start=start, end=end)
    # 双口径差异监控（P3 指令第 2 节第 3 条）：与广度同批产出，保证同源
    result["caliber_diff"] = compute_caliber_diff(start=start, end=end)
    result["news"] = build_news_board_signal(collect=with_news, max_pages=news_pages)

    out = layer_dir("research") / "layer3_refresh.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    result["manifest_path"] = str(out)
    logger.info("layer3 refresh done: %s", out)
    return result
