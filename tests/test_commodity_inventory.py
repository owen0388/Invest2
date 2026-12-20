"""商品可交割仓单、近远月定价结构与策略版本绑定（v2.1）自动化校验。"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db.lake import read_dataset  # noqa: E402
from app.p8 import commodity_api as ca  # noqa: E402
from app.research.commodity import (  # noqa: E402
    COMMODITY_SIGNAL_VERSION,
    SIGNAL_STATS_PATH,
    _clean_wsr_frame,
    get_commodity_signal_meta,
    load_commodity_signal_stats,
)


def test_clean_wsr_frame_prevents_double_counting() -> None:
    """验证三大防污染红线：剔除广期所小计、大商所分库空名子行、INE国际铜(BC)。"""
    raw = pd.DataFrame([
        # GFEX PS: 2 detail rows + 1 小计 row (must NOT double count!)
        {"trade_date": "20261218", "symbol": "PS", "fut_name": "多晶硅", "warehouse": "中物流", "vol": 5000, "vol_chg": 0, "unit": "手"},
        {"trade_date": "20261218", "symbol": "PS", "fut_name": "多晶硅", "warehouse": "中储", "vol": 6280, "vol_chg": 0, "unit": "手"},
        {"trade_date": "20261218", "symbol": "PS", "fut_name": "多晶硅小计", "warehouse": None, "vol": 11280, "vol_chg": 0, "unit": "手"},
        # DCE LH: group parent + None subsidiary sub-rows (must NOT double count!)
        {"trade_date": "20261218", "symbol": "LH", "fut_name": "生猪", "warehouse": "中粮肉食", "vol": 675, "vol_chg": 0, "unit": "手"},
        {"trade_date": "20261218", "symbol": "LH", "fut_name": None, "warehouse": "江苏中粮", "vol": 300, "vol_chg": 0, "unit": "手"},
        {"trade_date": "20261218", "symbol": "LH", "fut_name": None, "warehouse": "吉林中粮", "vol": 375, "vol_chg": 0, "unit": "手"},
        # SHFE CU + INE CU(BC) mixed under symbol CU
        {"trade_date": "20261218", "symbol": "CU", "fut_name": "铜", "warehouse": "中储吴淞", "vol": 13406, "vol_chg": -100, "unit": "吨"},
        {"trade_date": "20261218", "symbol": "CU", "fut_name": "铜(BC)", "warehouse": "洋山保税", "vol": 5000, "vol_chg": 0, "unit": "吨"},
    ])
    sym_to_code = {"PS": "PS.GFE", "LH": "LH.DCE", "CU": "CU.SHF"}
    cleaned = _clean_wsr_frame(raw, sym_to_code).set_index("fut_code")
    assert float(cleaned.loc["PS.GFE", "wsr_vol"]) == 11280.0
    assert float(cleaned.loc["LH.DCE", "wsr_vol"]) == 675.0
    assert float(cleaned.loc["CU.SHF", "wsr_vol"]) == 13406.0


def test_signal_stats_artifact_version_bound() -> None:
    """验证统计产物由审计脚本生成并与 COMMODITY_SIGNAL_VERSION 绑定，不依赖手抄常量。"""
    assert SIGNAL_STATS_PATH.exists(), "缺少 config/commodity_signal_stats.json"
    art = load_commodity_signal_stats()
    assert art.get("signal_version") == COMMODITY_SIGNAL_VERSION
    assert art.get("snapshot_audit", {}).get("industry_inventory_values") == ["UNKNOWN"]

    meta = get_commodity_signal_meta()
    for code in ("DOUBLE_ICE", "EXTREME_BOTTOM_TURN", "LOW_WAVE1_BREAK", "HIGH_TOP_ESCAPE"):
        assert code in meta
        assert meta[code]["signal_version"] == COMMODITY_SIGNAL_VERSION
        assert meta[code]["stats"].get("dedup_n", 0) > 0
        assert COMMODITY_SIGNAL_VERSION in meta[code]["horizon_text"]


def test_snapshot_three_independent_inventory_fields() -> None:
    """验证 p8_commodity_trend 全量快照包含三独立字段且全行业库存诚实标 UNKNOWN。"""
    df = read_dataset("p8_commodity_trend", "research", date_col="trade_date")
    assert len(df) >= 50000
    for col in (
        "deliverable_inventory_state",
        "near_term_pricing_state",
        "industry_inventory_state",
        "phys_code",
        "phys_label",
        "signal_version",
    ):
        assert col in df.columns

    # 全行业厂库/社库未接入前必须统一为 UNKNOWN，严禁凭仓单强行推断
    assert set(df["industry_inventory_state"].dropna().unique()) == {"UNKNOWN"}
    assert set(df["signal_version"].dropna().unique()) == {COMMODITY_SIGNAL_VERSION}

    # 多晶硅 PS.GFE 在 2026-12-18 必须识别 11/30 集中注销悬崖并归为中性/分歧
    ps = df[(df["fut_code"] == "PS.GFE") & (df["trade_date"] == "2026-12-18")]
    assert len(ps) == 1
    row = ps.iloc[0]
    assert bool(row["wsr_cliff_20d"]) is True
    assert row["phys_code"] == "NEUTRAL"
    assert row["deliverable_inventory_state"] == "HIGH_OR_BUILD"
    assert row["near_term_pricing_state"] == "NEAR_PREMIUM"
    assert row["industry_inventory_state"] == "UNKNOWN"


def test_commodity_api_exposes_version_and_methodology() -> None:
    """验证列表、详情、个股风向标 API 均透出版本号、方法论与三独立字段。"""
    lst = ca.list_commodities_payload()
    assert lst["signal_version"] == COMMODITY_SIGNAL_VERSION
    assert "wsr_pct_1y_spec" in lst["inventory_methodology"]
    assert "basis_pct_spec" in lst["inventory_methodology"]
    ps_item = next(c for c in lst["commodities"] if c["fut_code"] == "PS.GFE")
    assert ps_item["industry_inventory_state"] == "UNKNOWN"
    assert ps_item["deliverable_inventory_state"] == "HIGH_OR_BUILD"
    assert ps_item["near_term_pricing_state"] == "NEAR_PREMIUM"

    det = ca.commodity_detail_payload("PS.GFE", days=60, stock_code="600438.SH")
    assert det["signal_version"] == COMMODITY_SIGNAL_VERSION
    assert det["commodity"]["industry_inventory_state"] == "UNKNOWN"
    assert det["series"][-1]["industry_inventory_state"] == "UNKNOWN"

    linked = ca.get_stock_linked_commodities("600438.SH", "2026-12-18")
    ps_link = next(x for x in linked if x["fut_code"] == "PS.GFE")
    assert ps_link["industry_inventory_state"] == "UNKNOWN"
    assert ps_link["signal_version"] == COMMODITY_SIGNAL_VERSION
