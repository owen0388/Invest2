"""P8 API 契约。

说明：本机沙箱内 ``asyncio`` 事件循环不可用（连 ``asyncio.run(asyncio.sleep(0))`` 都会挂起），
Starlette 的 TestClient / httpx ASGITransport 因此无法运行。契约测试改为：

1. 用 ``app.openapi()`` 校验路径、方法与参数声明；
2. 直接调用路由处理函数，校验返回体内容与纪律字段。

这与「发真实 HTTP 请求」在语义上等价，差别只是不经过 ASGI 传输层。
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest
from fastapi import HTTPException

from app.p8 import api as p8api
from app.p8 import discipline as dc

FORBIDDEN = dc.FORBIDDEN_FIELDS


def _walk(obj: Any, depth: int = 0) -> Iterator[tuple[str, Any]]:
    if depth > 6:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k), v
            yield from _walk(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj[:50]:
            yield from _walk(v, depth + 1)


class TestOpenAPI:
    def test_paths_declared(self):
        from main import app

        spec = app.openapi()
        paths = set(spec["paths"])
        for ep in (
            "/api/meta/status", "/api/radar", "/api/rankings/boards",
            "/api/rankings/etfs", "/api/rankings/stocks", "/api/boards/{board_id}",
            "/api/shadow/ledger", "/api/methodology",
        ):
            assert ep in paths, f"缺接口 {ep}"
        assert "/health" in paths

    def test_no_write_methods(self):
        from main import app

        spec = app.openapi()
        for path, ops in spec["paths"].items():
            if not path.startswith("/api"):
                continue
            assert set(ops) <= {"get"}, f"{path} 出现了非 GET 方法：{set(ops)}"


class TestEnvelope:
    def test_every_endpoint_carries_disclaimer(self):
        payloads = {
            "meta": p8api.meta_status(),
            "radar": p8api.radar(),
            "boards": p8api.rankings_boards(caliber=None, level=None, zone=None, executable=None,
                                            sort="strength_pct", order="desc", limit=5, offset=0),
            "etfs": p8api.rankings_etfs(caliber=None, level=None, board_id=None, executable=None,
                                        max_premium=None, sort="ret20", order="desc", limit=5, offset=0),
            "stocks": p8api.rankings_stocks(board_id=None, role=None, risk=None, caliber=None,
                                            keyword=None, sort="ret20_pct", order="desc", limit=5, offset=0),
            "methodology": p8api.methodology(),
        }
        for name, payload in payloads.items():
            assert payload.get("benchmark_disclaimer") == dc.BENCHMARK_DISCLAIMER, name
            assert payload.get("disclaimer") == dc.DISCLAIMER, name


class TestMeta:
    def test_status_shape(self):
        s = p8api.meta_status()
        assert s["anchor_date"]
        assert isinstance(s["stale"], bool)
        assert s["tables"], "缺少依赖表清单"
        names = {t["name"] for t in s["tables"]}
        assert "p8_board_rank" in names and "board_trend" in names
        assert s["market_state"]["state"] in ("trend_bull", "trend_bear", "unknown")

    def test_fresh_tables_not_flagged(self):
        s = p8api.meta_status()
        anchor = s["anchor_date"]
        for t in s["tables"]:
            if t["name"].startswith("p8_") and t["last_date"] == anchor:
                assert not t["stale"], f"{t['name']} 与锚点同日却被判过期"


class TestRadar:
    def test_zone_partition(self):
        r = p8api.radar()
        z = r["zones"]
        ids = [b["board_id"] for grp in z.values() for b in grp]
        assert len(ids) == len(set(ids)), "同一板块出现在多个区间"
        assert r["counts"]["entry"] == len(z["entry"])
        assert r["counts"]["hold"] == len(z["hold"])
        assert r["counts"]["exit"] == len(z["exit"])

    def test_sample_labelled(self):
        """三种状态互斥：BURNED_OOS 区间 / LIVE 前瞻 / IS 段。"""
        r = p8api.radar()
        a = r["anchor_date"]
        if dc.BURNED_OOS_START <= a <= dc.BURNED_OOS_END:
            assert r["oos_label"] == dc.BURNED_OOS
        elif a >= dc.LIVE_FORWARD_START:
            assert r["oos_label"] == dc.LIVE_FORWARD, "11-25 之后既不是 IS 也不是已烧毁，必须标 LIVE 前瞻"
        else:
            assert r["oos_label"] == ""


class TestRankings:
    def test_boards_sorted_desc(self):
        r = p8api.rankings_boards(caliber="csi_exact", level="L1", zone=None, executable=None,
                                  sort="strength_pct", order="desc", limit=20, offset=0)
        vals = [row["strength_pct"] for row in r["rows"]]
        assert vals == sorted(vals, reverse=True)
        assert r["total"] >= len(r["rows"])

    def test_bad_sort_rejected(self):
        with pytest.raises(HTTPException) as exc:
            p8api.rankings_boards(caliber=None, level=None, zone=None, executable=None,
                                  sort="drop table", order="desc", limit=5, offset=0)
        assert exc.value.status_code == 400

    def test_etf_rows_have_cost_hint(self):
        r = p8api.rankings_etfs(caliber=None, level=None, board_id=None, executable=None,
                                max_premium=None, sort="ret20", order="desc", limit=10, offset=0)
        assert r["rows"]
        # 实现缺口改为从 P7 载体对比表动态读取，不再写死 1.1pp
        from app.p8.discipline import etf_gap_hint

        gap = etf_gap_hint()
        assert gap is not None
        assert all(row["cost_hint_annual"] == pytest.approx(gap) for row in r["rows"])

    def test_stock_filter_by_role(self):
        r = p8api.rankings_stocks(board_id=None, role="core", risk=None, caliber=None,
                                  keyword=None, sort="ret20_pct", order="desc", limit=20, offset=0)
        assert r["rows"]
        assert all("core" in (row["role_tags"] or "") for row in r["rows"])


class TestBoardDetail:
    def _one_board(self) -> str:
        r = p8api.rankings_boards(caliber="csi_exact", level="L1", zone=None, executable=None,
                                  sort="strength_pct", order="desc", limit=1, offset=0)
        return str(r["rows"][0]["board_id"])

    def test_detail_has_series_and_roles(self):
        d = p8api.board_detail(self._one_board(), days=120)
        assert d["trend"], "缺趋势序列"
        assert d["roles"], "缺成分股角色"
        assert d["price_note"]
        assert d["info"]["board_id"] == d["board_id"]

    def test_unknown_board_404(self):
        with pytest.raises(HTTPException) as exc:
            p8api.board_detail("csi:999999.XX", days=30)
        assert exc.value.status_code == 404


class TestShadowAndMethodology:
    def test_ledger_readonly_shape(self):
        led = p8api.shadow_ledger(limit=50)
        assert led["status"] in ("ok", "empty")
        assert led["disclaimer"]

    def test_methodology_contents(self):
        m = p8api.methodology()
        assert m["benchmark"]["code"] == "000300.SH"
        assert len(m["price_division"]) >= 4
        assert "0–100" in m["percentile_hint"] or "0-100" in m["percentile_hint"]


class TestForbiddenFields:
    def test_no_forbidden_key_anywhere(self):
        payloads = [
            p8api.meta_status(),
            p8api.radar(),
            p8api.rankings_boards(caliber=None, level=None, zone=None, executable=None,
                                  sort="strength_pct", order="desc", limit=10, offset=0),
            p8api.rankings_etfs(caliber=None, level=None, board_id=None, executable=None,
                                max_premium=None, sort="ret20", order="desc", limit=10, offset=0),
            p8api.rankings_stocks(board_id=None, role=None, risk=None, caliber=None,
                                  keyword=None, sort="ret20_pct", order="desc", limit=10, offset=0),
            p8api.shadow_ledger(limit=10),
            p8api.methodology(),
        ]
        for payload in payloads:
            for key, _ in _walk(payload):
                low = key.lower()
                for bad in FORBIDDEN:
                    assert bad not in low or low in {"forbidden_fields"}, f"响应含禁用字段 {key}"
