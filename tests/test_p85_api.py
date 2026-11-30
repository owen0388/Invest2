"""P8.5 驾驶舱接口契约：形状、筛选、只读、负面清单与文案覆盖。"""

from __future__ import annotations

from typing import Any, Iterator

import pytest
from fastapi import HTTPException

from app.p8 import api as p8api
from app.p8 import cockpit as ck
from app.p8 import discipline as dc


def _walk(obj: Any, depth: int = 0) -> Iterator[tuple[str, Any]]:
    if depth > 6:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k), v
            yield from _walk(v, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:200]:
            yield from _walk(item, depth + 1)


class TestCockpitEndpoint:
    def test_shape(self):
        r = p8api.cockpit()
        assert r["anchor_date"]
        assert len(r["zones"]) == len(ck.ZONE_ORDER)
        assert [g["zone_label"] for g in r["zones"]] == list(ck.ZONE_ORDER)
        assert sum(r["counts"].values()) == r["total"] == r["total_all"]

    def test_each_group_has_subtitle(self):
        r = p8api.cockpit()
        for g in r["zones"]:
            assert g["zone_subtitle"], f"{g['zone_label']} 缺副标题"
            assert g["count"] == len(g["boards"])

    def test_boards_carry_full_rule_detail(self):
        r = p8api.cockpit()
        board = next(b for g in r["zones"] for b in g["boards"])
        for k in (*ck.OPP_KEYS, *ck.RISK_KEYS):
            assert k in board
        for k in ("opportunity_readiness", "risk_level", "met_conditions",
                  "missing_conditions", "wait_for_trigger", "style", "zone_label"):
            assert k in board

    def test_filter_by_style(self):
        r = p8api.cockpit(style="dividend")
        assert r["total"] > 0
        assert all(b["style"] == "dividend" for g in r["zones"] for b in g["boards"])
        assert sum(r["counts"].values()) == r["total"]

    def test_filter_executable_only(self):
        r = p8api.cockpit(executable_only=True)
        assert all(b["executable"] for g in r["zones"] for b in g["boards"])
        assert 0 < r["total"] < r["total_all"]

    def test_filter_level_l2(self):
        r = p8api.cockpit(level="L2")
        assert all(b["level"] == "L2" for g in r["zones"] for b in g["boards"])

    def test_filter_by_zone(self):
        r = p8api.cockpit(zone=ck.ZONE_LEFT)
        assert all(g["count"] == 0 for g in r["zones"] if g["zone_label"] != ck.ZONE_LEFT)

    def test_bad_style_rejected(self):
        with pytest.raises(HTTPException) as ei:
            p8api.cockpit(style="value")
        assert ei.value.status_code == 400

    def test_bad_zone_rejected(self):
        with pytest.raises(HTTPException) as ei:
            p8api.cockpit(zone="买买买")
        assert ei.value.status_code == 400

    def test_ordering_within_groups(self):
        r = p8api.cockpit()
        opp = next(g for g in r["zones"] if g["zone_label"] == ck.ZONE_RIGHT)
        vals = [b["opportunity_readiness"] for b in opp["boards"]]
        assert vals == sorted(vals, reverse=True)
        risk = next(g for g in r["zones"] if g["zone_label"] == ck.ZONE_RISK)
        rv = [b["risk_level"] for b in risk["boards"]]
        assert rv == sorted(rv, reverse=True)

    def test_envelope_has_notes(self):
        r = p8api.cockpit()
        assert r["cockpit_note"]
        assert r["zone_rule_note"]
        assert r["benchmark_disclaimer"] == dc.BENCHMARK_DISCLAIMER
        assert r["disclaimer"] == dc.DISCLAIMER

    def test_burned_oos_labelled(self):
        r = p8api.cockpit()
        expect = dc.oos_label(r["anchor_date"])
        assert r["oos_label"] == expect


class TestCockpitStats:
    def test_shape(self):
        r = p8api.cockpitStats() if hasattr(p8api, "cockpitStats") else p8api.cockpit_stats()
        s = r["shadow"]
        assert s["start"] == "2026-11-25"
        assert len(s["zones"]) == len(ck.ZONE_ORDER)
        assert s["status"] in ("ok", "accumulating")
        for z in s["zones"]:
            assert z["zone_label"] in ck.ZONE_ORDER
            if z["status"] != "ok":
                assert z["status"] == "accumulating"

    def test_no_win_rate_when_accumulating(self):
        s = (p8api.cockpit_stats())["shadow"]
        if s["status"] == "accumulating":
            for z in s["zones"]:
                if z["n"] < s["min_samples"]:
                    assert z["win_rate_20d"] is None or z["status"] == "accumulating"


class TestBoardDetailCockpit:
    def test_detail_has_cockpit_block(self):
        r = p8api.board_detail("csi:000932.SH", days=120)
        c = r["cockpit"]
        assert c, "详情未带驾驶舱字段"
        assert c["zone_label"] in ck.ZONE_ORDER
        for k in (*ck.OPP_KEYS, *ck.RISK_KEYS):
            assert isinstance(c[k], bool)
        assert c["met_conditions"] and c["missing_conditions"] and c["wait_for_trigger"]

    def test_detail_cockpit_matches_snapshot(self):
        snap = ck.load_snapshot()
        if snap.empty:
            pytest.skip("快照为空")
        row = snap.iloc[0]
        r = p8api.board_detail(row["board_id"], days=60)
        assert r["cockpit"]["zone_label"] == row["zone_label"]
        assert r["cockpit"]["opportunity_readiness"] == row["opportunity_readiness"]


class TestNegativeList:
    def test_no_forbidden_key_or_text(self):
        payloads = [p8api.cockpit(), p8api.cockpit_stats(), p8api.board_detail("csi:000932.SH", days=60)]
        for payload in payloads:
            for key, val in _walk(payload):
                low = key.lower()
                for bad in dc.FORBIDDEN_FIELDS:
                    assert bad not in low or low in {"forbidden_fields"}, f"禁用字段 {key}"
                if isinstance(val, str):
                    for bad in ("综合评分", "建议买入", "目标价", "自动买入"):
                        assert bad not in val, f"文案出现禁用词「{bad}」：{val[:60]}"

    def test_allowed_fields_declared(self):
        r = p8api.cockpit()
        board = next(b for g in r["zones"] for b in g["boards"])
        for k in ("zone_label", "opportunity_readiness", "risk_level", "met_conditions"):
            assert k in board
            assert k in dc.ALLOWED_FIELDS

    def test_zone_labels_are_not_scores(self):
        """状态区是分类标签，不是分数；不允许出现 XX分 之类的表述。"""
        r = p8api.cockpit()
        for g in r["zones"]:
            assert "分" not in g["zone_label"] or g["zone_label"].endswith("区")


class TestOpenApiReadonly:
    def test_new_paths_are_get_only(self):
        import main

        spec = main.app.openapi()
        assert "/api/cockpit" in spec["paths"]
        assert "/api/cockpit/stats" in spec["paths"]
        for p in ("/api/cockpit", "/api/cockpit/stats"):
            assert set(spec["paths"][p].keys()) == {"get"}, f"{p} 出现了非 GET 方法"

    def test_no_write_path_in_router(self):
        for route in p8api.router.routes:
            assert set(getattr(route, "methods", set())) <= {"GET"}
