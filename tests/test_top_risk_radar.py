"""顶部风险雷达（top_risk_v1.0）10 项门禁产物、盘后 PIT 隔离与 API 整合自动化测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db.lake import read_dataset  # noqa: E402
from app.p8.top_risk_api import get_top_risk_map  # noqa: E402
from app.research.top_risk import (  # noqa: E402
    TOP_RISK_DATASET,
    TOP_RISK_STATS_PATH,
    TOP_RISK_VERSION,
    get_rule_hash,
    load_top_risk_stats,
)


def test_top_risk_10_gates_artifact_passed() -> None:
    """验证 10 项上线前验收门禁全部通过且规则版本/哈希一致。"""
    assert TOP_RISK_STATS_PATH.exists(), "缺少 config/top_risk_stats.json"
    art = load_top_risk_stats()
    assert art.get("rule_version") == TOP_RISK_VERSION
    assert art.get("rule_hash") == get_rule_hash()
    assert art.get("all_10_gates_passed") is True
    assert all(art.get("checklist_10", {}).values())
    assert art.get("pit_audit", {}).get("pit_violations_count") == 0


def test_top_risk_snapshot_strict_post_close_pit() -> None:
    """验证落盘快照中每条记录均严格满足 ann_date < trade_date（零盘后穿越）。"""
    df = read_dataset(TOP_RISK_DATASET, "research", date_col="trade_date")
    assert not df.empty
    has_ann = df["ann_date"].notna() & (df["ann_date"].astype(str).str.len() == 10)
    violations = df[has_ann & (df["ann_date"].astype(str) >= df["trade_date"].astype(str))]
    assert len(violations) == 0, f"发现 {len(violations)} 行盘后公告穿越！"
    assert set(df["rule_version"].dropna().unique()) == {TOP_RISK_VERSION}


def test_top_risk_api_returns_structured_snapshot() -> None:
    """验证 API 返回含原始因子、版本哈希、仓位指导与历史实证摘要的完整结构。"""
    m = get_top_risk_map("300502.SZ", ["2026-12-18"])
    assert "2026-12-18" in m
    snap = m["2026-12-18"]
    assert snap["rule_version"] == TOP_RISK_VERSION
    assert snap["rule_hash"] == get_rule_hash()
    assert snap["risk_level"] in ("NONE", "YELLOW", "ORANGE", "RED")
    assert "position_guidance" in snap and snap["position_guidance"]
    assert "metrics" in snap and "bias120" in snap["metrics"]
    assert "前向观察" in snap["observation_tag"]
