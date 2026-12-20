"""公司财务兑现度（FUNDAMENTAL_DELIVERY v1.0）严格 PIT、负基数与分物种豁免自动化测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.p8.delivery_api import get_fundamental_delivery  # noqa: E402
from app.research.fundamental_delivery import (  # noqa: E402
    DELIVERY_VERSION,
    _classify_profit_change,
)


def test_negative_base_and_turnaround_classification() -> None:
    """验证单季扣非负基数、扭亏为盈、由盈转亏、亏损收窄/扩大不输出失真同比。"""
    curr = np.array([150.0, 50.0, -30.0, -40.0, -120.0, np.nan])
    prev = np.array([100.0, -20.0, 80.0, -100.0, -80.0, 50.0])
    states, pcts = _classify_profit_change(curr, prev)

    assert list(states) == ["BOTH_POS", "TURN_PROFIT", "TURN_LOSS", "LOSS_NARROW", "LOSS_WIDEN", "NA"]
    assert round(float(pcts[0]), 2) == 50.0
    assert np.isnan(pcts[1])  # 扭亏为盈不输出失真百分比
    assert np.isnan(pcts[2])  # 由盈转亏不输出失真百分比
    assert round(float(pcts[3]), 2) == 60.0  # 减亏 60%
    assert round(float(pcts[4]), 2) == -50.0  # 增亏 50%
    assert np.isnan(pcts[5])


def test_strict_pit_disclosure_cutoff() -> None:
    """严格 PIT 验证：在 2026Q3 公告日前查询，绝不能穿越看到 2026Q3 财报。"""
    # 新易盛 2026-09-30 季报公告日为 2026-10-30
    before = get_fundamental_delivery("300502.SZ", "2026-10-20")
    after = get_fundamental_delivery("300502.SZ", "2026-12-18")
    assert before is not None and after is not None
    assert before["version"] == DELIVERY_VERSION
    assert before["report_end_date"] == "2026-06-30"
    assert before["ann_date"] <= "2026-10-20"
    assert after["report_end_date"] == "2026-09-30"
    assert after["ann_date"] <= "2026-12-18"
    assert len(after["dimensions"]) == 6
    # 不允许输出虚假综合精确数值分
    assert "composite_score" not in after


def test_strict_pit_peer_universe_no_future_leak() -> None:
    """验证同业基准同样受 ann_date <= as_of_date 严格约束，不提前偷看未公告同业。"""
    # 2026-10-30 当天通信设备尚未全部公告完 Q3；到 2026-12-18 样本量应 >= 10-30 当天
    d_early = get_fundamental_delivery("300502.SZ", "2026-10-30")
    d_late = get_fundamental_delivery("300502.SZ", "2026-12-18")
    assert d_early is not None and d_late is not None
    assert d_early["report_end_date"] == "2026-09-30"
    assert d_late["report_end_date"] == "2026-09-30"
    assert d_early["peer_sample_n"] <= d_late["peer_sample_n"]


def test_archetype_exemptions_and_transparent_missingness() -> None:
    """验证未盈利研发期医药豁免利润/ROIC考核，周期股透明展示负基数同业缺失率。"""
    # 周期股：通威股份（光伏设备大面积亏损，正基数同比有效样本数应显著低于总同业数）
    tw = get_fundamental_delivery("600438.SH", "2026-12-18")
    assert tw is not None
    assert tw["company_archetype"] == "CYCLICAL_COMMODITY"
    dedt_dim = next(d for d in tw["dimensions"] if d["key"] == "dedt_profit")
    assert dedt_dim["peer_valid_n"] < dedt_dim["peer_total_n"]
    assert dedt_dim["peer_missing_pct"] is not None and dedt_dim["peer_missing_pct"] > 0

    # 未盈利研发期医药：百利天恒（688506.SH）应自动识别为 RD_BIOTECH 并豁免利润与 ROIC
    bio = get_fundamental_delivery("688506.SH", "2026-12-18")
    assert bio is not None
    assert bio["company_archetype"] == "RD_BIOTECH"
    bio_dims = {d["key"]: d for d in bio["dimensions"]}
    assert bio_dims["dedt_profit"]["exempt"] is True
    assert bio_dims["roic"]["exempt"] is True
    assert "跑道" in bio_dims["safety"]["value_text"]
