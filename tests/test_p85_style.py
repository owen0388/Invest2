"""P8.5 行业风格静态分类：覆盖率与合法性。

分类决定「用哪个估值锚」，必须 100% 覆盖且不含未定义值——否则某个板块会悄悄
落进「无条件通过」或「永远不通过」的漏洞里。
"""

from __future__ import annotations

import pytest

from app.db.lake import read_dataset
from app.p8.style import CONFIG_PATH, STYLE_ANCHOR, STYLES, coverage, load_style_config, style_map


def _board_ids() -> list[str]:
    df = read_dataset("p8_board_rank", "research", date_col="trade_date")
    if df.empty:
        pytest.skip("板块榜为空")
    return sorted(df["board_id"].astype(str).unique())


class TestStyleConfig:
    def test_config_exists(self):
        assert CONFIG_PATH.exists(), "config/board_style.yaml 缺失"

    def test_only_three_styles(self):
        cfg = load_style_config()
        assert set(cfg["map"].values()) <= set(STYLES)
        assert set(STYLES) == {"cyclical", "dividend", "growth"}

    def test_every_board_classified(self):
        ids = _board_ids()
        cov = coverage(ids)
        assert cov["complete"] is True, f"未分类板块：{cov['missing']}"
        assert cov["total"] == len(ids)
        assert cov["classified"] == len(ids)

    def test_all_three_styles_used(self):
        cov = coverage(_board_ids())
        for s in STYLES:
            assert cov["counts"][s] > 0, f"{s} 一个板块都没有，分类表大概率写错了"

    def test_no_extra_ids(self):
        """配置里不该出现榜单之外的板块（防止改名后残留旧键）。"""
        extra = set(style_map()) - set(_board_ids())
        assert not extra, f"配置含榜单外板块：{sorted(extra)[:5]}"

    def test_anchor_text_present(self):
        assert all(STYLE_ANCHOR[s] for s in STYLES)
