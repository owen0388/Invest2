"""Phase 1 产业链图谱与细分环节监测测试。"""

from __future__ import annotations

import pandas as pd


class TestIndustryChainsConfigAndApi:
    def test_yaml_config_loads_and_has_valid_topology(self):
        from app.research.chains import load_chains_config

        cfg = load_chains_config()
        chains = cfg["chains"]
        assert len(chains) >= 12
        node_total = 0
        for ch in chains:
            node_ids = {n["id"] for n in ch["nodes"]}
            node_total += len(node_ids)
            for nd in ch["nodes"]:
                assert nd["stage"] in ("upstream", "midstream", "downstream")
                assert len(nd["stocks"]) >= 1
                for up in nd.get("upstream_ids") or []:
                    assert up in node_ids, f"invalid upstream_id {up} in {ch['id']}"
        assert node_total >= 40

    def test_chains_api_overview_detail_and_node(self):
        from app.p8 import api

        ov = api.chains_overview()
        assert ov["total_chains"] >= 12
        assert ov["total_nodes"] >= 40
        assert "highlights" in ov
        for key in ("strengthening", "starting", "deep_value", "crowded", "transmission"):
            assert key in ov["highlights"]

        pcb = api.chain_detail("pcb", days=120)
        assert pcb["chain"]["chain_id"] == "pcb"
        assert len(pcb["stages"]) == 3
        assert len(pcb["edges"]) >= 3
        assert len(pcb["trend"]) > 0

        cloth = api.chain_node_detail("pcb", "electronic_cloth", days=120)
        assert cloth["node"]["node_id"] == "electronic_cloth"
        assert len(cloth["stocks"]) >= 4
        assert any(d["node_id"] == "ccl" for d in cloth["downstream_nodes"])

    def test_company_detail_returns_mainbz_financials_and_announcements(self):
        from app.p8 import api
        from app.providers.cninfo import classify_announcement

        cat, is_risk, is_noise = classify_announcement("关于控股股东减持股份计划公告")
        assert cat == "减持风险" and is_risk is True and is_noise is False

        res = api.company_detail("600176.SH", days=120)
        assert res["in_chain_pool"] is True
        p = res["profile"]
        assert p["ts_code"] == "600176.SH"
        assert len(p["chain_positions"]) >= 1
        assert len(p["mainbz"]) >= 1
        assert all(m["item"] not in ("产品", "行业", "地区", "合计", "小计") for m in p["mainbz"])
        assert len(p["financials"]) >= 1
        assert len(res["trend"]) > 0

        res2 = api.company_detail("300308.SZ", days=120)
        assert any("光通信" in m["item"] for m in res2["profile"]["mainbz"])
        assert all(m["item"] not in ("产品", "行业", "地区", "合计") for m in res2["profile"]["mainbz"])
