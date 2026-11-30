"""价格消费方枚举与角色特征口径（2026-11-26 变更后）。"""

from __future__ import annotations

import pytest

from app.research.price_audit import audit_consumers, audit_role_feature_caliber


class TestConsumers:
    def test_all_consumers_read_adjusted(self):
        m = audit_consumers()
        assert m["status"] == "ok"
        bad = [r for r in m["rows"] if not r["ok"]]
        assert not bad, f"以下消费方未走复权口径：{bad}"
        assert m["all_ok"] is True

    def test_covers_expected_modules(self):
        m = audit_consumers()
        for mod in ("p7_engine", "etf_map", "roles", "p8.snapshot", "backtest"):
            assert mod in m["modules"], f"枚举漏掉了 {mod}"

    def test_board_index_is_deliberately_unadjusted(self):
        """板指是价格指数：断言必须是「等于收盘比」，不能被误加复权。"""
        m = audit_consumers()
        row = [r for r in m["rows"] if r["module"] == "backtest" and "板块持有期收益" in r["consumer"]]
        assert row and row[0]["ok"]
        assert "价格指数" in row[0]["assertion"] or "不复权" in row[0]["assertion"]


class TestRoleCaliber:
    def test_roles_use_adjusted_price(self):
        m = audit_role_feature_caliber(sample=6)
        if m.get("status") != "ok":
            pytest.skip(f"角色快照不可用：{m.get('status')}")
        assert m["uses_adjusted"] is True, "角色特征仍未使用复权价"
        assert m["max_abs_diff_vs_adjusted"] < 1e-9
        assert m["mean_abs_diff_vs_unadjusted"] > 1e-4, "与未复权口径没有差异，说明改动没生效"
