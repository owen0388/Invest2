"""P5 第二版复合：方向符号、规则差异清单、与 V1 同构。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.research.composite_v2 import (
    UNCHANGED_RULES,
    build_composite_v2,
    rule_diff,
)
from app.research.splits import IS_END


def _panel(days: int = 30, boards: int = 10) -> pd.DataFrame:
    rng = np.random.default_rng(3)
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2022-01-03", periods=days)]
    rows = []
    for day in dates:
        for b in range(boards):
            rows.append({
                "trade_date": day,
                "board_id": f"csi:{b:06d}.SH",
                "caliber": "csi_exact",
                "level": "L1",
                "name": f"板块{b}",
                "q_ret20": rng.random(),
                "q_pb": rng.random(),
            })
    return pd.DataFrame(rows)


class TestRuleDiff:
    def test_identical_rules_give_empty_diff(self):
        assert rule_diff(["q_ret20", "q_ret60"], {"q_ret20": 1, "q_ret60": 1}) == []

    def test_factor_set_change_is_reported(self):
        diff = rule_diff(["q_ret20"], {"q_ret20": 1, "q_pb": 1})
        assert len(diff) == 1
        assert diff[0]["item"] == "factor_set"

    def test_direction_change_is_also_reported(self):
        diff = rule_diff(["q_pb"], {"q_pb": -1})
        items = {d["item"] for d in diff}
        assert "factor_direction" in items

    def test_unchanged_rules_cover_all_p4_levers(self):
        """V2 不许动的那些开关，必须在清单里显式列出，便于比对。"""
        for key in ("admission", "orthogonalization", "combination", "tracks",
                    "cost", "controls", "eval_start", "benchmarks"):
            assert key in UNCHANGED_RULES


class TestCompositeV2:
    def test_direction_flip_is_mirror(self):
        """方向取反 = 排名镜像。pandas 的 rank(pct=True) 取值 1/n..1，
        因此两个方向的 rank 之和恒为 (n+1)/n，这是可断言的恒等式。"""
        from app.research.composite import _rank_pct

        v = np.array([0.3, 0.7, 0.5, 0.2, 0.1, 0.6, 0.8, 1.0, 0.9, 0.4])
        n = len(v)
        a = _rank_pct(v)
        b = _rank_pct(-v)
        assert np.allclose(a + b, (n + 1) / n)

    def test_direction_flip_reverses_top_board(self):
        from app.research.composite import _rank_pct

        v = np.array([0.3, 0.7, 0.5, 0.2, 0.1])
        top_up = int(np.argmax(_rank_pct(v)))
        top_down = int(np.argmax(_rank_pct(-v)))
        assert top_up != top_down
        assert top_up == int(np.argmin(v)) or top_down == int(np.argmin(v))

    def test_v2_schema_matches_v1(self):
        panel = _panel()
        out = build_composite_v2(panel, {"q_ret20": 1, "q_pb": 1}, persist=False)
        assert out["status"] == "ok"
        assert out["factor_count"] == 2
        assert out["first_date"] <= out["last_date"]
        assert set(out["directions"]) == {"q_ret20", "q_pb"}

    def test_no_factor_returns_stop(self):
        out = build_composite_v2(_panel(), {}, persist=False)
        assert out["status"] == "no_factor"
        assert out["stop"] is True

    def test_empty_panel_safe(self):
        out = build_composite_v2(pd.DataFrame(), {"q_pb": 1}, persist=False)
        assert out["status"] == "empty_panel"

    def test_v2_stays_within_input_dates(self):
        panel = _panel()
        out = build_composite_v2(panel, {"q_pb": 1}, persist=False)
        assert out["last_date"] <= str(panel["trade_date"].max())
