"""行业风格静态分类（P8.5）。

分类写死在 ``config/board_style.yaml``，覆写全库 175 个板块（中证一/二级、申万一/二级）。
它不是动态打标，也不随行情变化——风格决定「用哪个估值锚」，属于定价逻辑的先验，
必须在跑数之前定死，否则就成了看结果挑口径。

三类与估值主锚：

* ``cyclical``（重资产周期/制造）→ ``q_pb``；
* ``dividend``（金融/高股息公用）→ ``q_pb`` + ``q_dv``；
* ``growth``（科技/成长/医药/消费）→ ``q_ep``（弱化 PB）。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..core.logging import get_logger

logger = get_logger(__name__)

CYCLICAL = "cyclical"
DIVIDEND = "dividend"
GROWTH = "growth"
STYLES = (CYCLICAL, DIVIDEND, GROWTH)

STYLE_LABEL = {CYCLICAL: "周期", DIVIDEND: "高股息", GROWTH: "成长"}
STYLE_ANCHOR = {
    CYCLICAL: "估值主锚 q_pb",
    DIVIDEND: "估值主锚 q_pb + q_dv",
    GROWTH: "估值主锚 q_ep（弱化 PB）",
}

CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "board_style.yaml"


@lru_cache(maxsize=1)
def load_style_config() -> dict[str, Any]:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    boards = raw.get("boards") or {}
    out: dict[str, str] = {}
    for board_id, item in boards.items():
        style = (item or {}).get("style")
        if style not in STYLES:
            raise ValueError(f"board_style.yaml 中 {board_id} 的风格非法：{style!r}")
        out[str(board_id)] = str(style)
    return {"version": raw.get("version"), "note": raw.get("note"), "map": out}


def style_map() -> dict[str, str]:
    return load_style_config()["map"]


def style_of(board_id: str) -> str | None:
    return style_map().get(str(board_id))


def coverage(board_ids: list[str]) -> dict[str, Any]:
    """覆盖率自检：返回未分类列表与三类计数，供报告与单测直接引用。"""
    m = style_map()
    missing = sorted({str(b) for b in board_ids if str(b) not in m})
    counts: dict[str, int] = {s: 0 for s in STYLES}
    for b in board_ids:
        s = m.get(str(b))
        if s:
            counts[s] += 1
    total = len(set(map(str, board_ids)))
    return {
        "total": total,
        "classified": total - len(missing),
        "missing": missing,
        "counts": counts,
        "share": {k: (v / total if total else 0.0) for k, v in counts.items()},
        "complete": not missing and total > 0,
    }
