"""7 年实证 4 维连续分位、独立风险闸门与历史条件赔率测试。"""

from __future__ import annotations


class TestEmpiricalScoringApi:
    def test_empirical_report_has_ic_weights_and_quintiles(self):
        from app.p8 import api

        res = api.empirical_report()
        rep = res["report"]
        for side in ("board", "stock"):
            m = rep[side]
            assert len(m["date_range"]) == 2
            assert abs(sum(m["weights"].values()) - 1.0) < 0.01
            assert len(m["quintile_summary"]) == 5
            q1 = m["quintile_summary"][0]
            q5 = m["quintile_summary"][4]
            assert q5["win_rate_60d"] > q1["win_rate_60d"]
            assert q5["empirical_rr_60d"] > q1["empirical_rr_60d"]

    def test_board_company_and_node_include_empirical_payload(self):
        from app.p8 import api, views

        views.reset_cache()
        # 板块详情
        bid = str(views.query("SELECT board_id FROM v_empirical_board LIMIT 1")["board_id"].iloc[0])
        bd = api.board_detail(bid, days=120)
        emp_b = bd["empirical"]
        assert emp_b is not None
        assert emp_b["risk_gate"] in ("PASS", "CAUTION", "VETO")
        assert 1 <= emp_b["quintile"] <= 5
        assert emp_b["sample_count"] and emp_b["sample_count"] > 0
        assert emp_b.get("rhythm_code") in (
            "GOLDEN_CAPITULATION", "CAPITULATION", "LEFT_TRIAL", "SHORT_OVERHEAT", "RIGHT_SWEET", "BEAR_WEAK", "NEUTRAL"
        )
        assert emp_b.get("rhythm_label")
        assert len(bd["empirical_history"]) >= 50

        # 公司详情（产业链核心股 + 非产业链全市场个股，如 600519.SH 贵州茅台）
        cd = api.company_detail("600176.SH", days=120)
        emp_s = cd["empirical"]
        assert emp_s is not None
        assert emp_s["risk_gate"] in ("PASS", "CAUTION", "VETO")
        assert 0 <= emp_s["composite_score"] <= 100
        assert emp_s["empirical_rr_60d"] and emp_s["empirical_rr_60d"] > 0

        cd_non_chain = api.company_detail("600519.SH", days=120)
        assert cd_non_chain["empirical"] is not None
        assert len(cd_non_chain["empirical_history"]) >= 50
        assert len(cd_non_chain["trend"]) >= 50
        assert len(cd_non_chain["profile"]["financials"]) >= 1
        assert len(cd_non_chain["profile"]["mainbz"]) >= 1

        # 产业链详情与细分环节均包含 7 年实证赔率及历史回看序列
        ch = api.chain_detail("pcb", days=120)
        assert ch["empirical"] is not None
        assert ch["empirical"]["risk_gate"] in ("PASS", "CAUTION", "VETO")
        assert len(ch["empirical_history"]) >= 50

        nd = api.chain_node_detail("pcb", "electronic_cloth", days=120)
        assert nd["empirical"] is not None
        assert nd["empirical"]["sample_count"] and nd["empirical"]["sample_count"] > 0
        assert len(nd["empirical_history"]) >= 50
        assert len(nd["cockpit_history"]) >= 50
        # 历史回看中触发 CAUTION/VETO 的日期必须有具体红牌明细（不能返回空列表）
        warn_days = [r for r in nd["empirical_history"] if r.get("risk_gate") != "PASS"]
        if warn_days:
            assert len(warn_days[0]["risk_flags"]) >= 1
        assert any(s.get("empirical_score") is not None for s in nd["stocks"])
        assert any(s.get("empirical_gate") in ("PASS", "CAUTION", "VETO") for s in nd["stocks"])
