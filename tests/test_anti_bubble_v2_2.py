"""v2.2 三重防泡沫硬闸门、状态机优先级修复与版本绑定审计 JSON 自动化测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.research.empirical import _assign_stock_rhythm  # noqa: E402


def test_state_machine_overheat_and_veto_block_golden_capitulation():
    """核心回归：20cm 涨停/5日暴涨≥10%/高乖离≥8% 或 VETO 红牌，严禁标为 GOLDEN_CAPITULATION。"""
    df = pd.DataFrame([
        # Case 0: 模拟新易盛 2026-11-27（跌破MA60超18%+dd60超28%+盈利+资金净流入，但5日暴涨+37.5%）-> 必须是 SHORT_OVERHEAT
        {"close": 226.8, "ma5": 195.0, "ma20": 200.0, "ma60": 302.0, "ret5": 0.375, "dd60": -0.50,
         "pb_pct": 0.33, "turn_pct": 0.80, "pe_ttm": 21.7, "risk_gate": "CAUTION", "mf_ok": True},
        # Case 1: 模拟 VETO 红牌 -> 严禁 GOLDEN_CAPITULATION（最多 CAPITULATION）
        {"close": 180.0, "ma5": 178.0, "ma20": 185.0, "ma60": 260.0, "ret5": 0.02, "dd60": -0.45,
         "pb_pct": 0.18, "turn_pct": 0.50, "pe_ttm": 17.5, "risk_gate": "VETO", "mf_ok": True},
        # Case 2: 真正的黄金冰点（未过热、非VETO、深水乖离+资金回流）-> 放行 GOLDEN_CAPITULATION
        {"close": 10.0, "ma5": 9.8, "ma20": 10.5, "ma60": 13.5, "ret5": 0.02, "dd60": -0.35,
         "pb_pct": 0.20, "turn_pct": 0.30, "pe_ttm": 12.0, "risk_gate": "CAUTION", "mf_ok": True},
    ])
    res = _assign_stock_rhythm(
        df["close"], df["ma5"], df["ma20"], df["ma60"],
        df["ret5"], df["dd60"], df["pb_pct"], df["turn_pct"],
        df["pe_ttm"], df["risk_gate"], mf_ok=df["mf_ok"],
    )
    assert res.iloc[0] == "SHORT_OVERHEAT", f"5日暴涨+37.5%竟被判为 {res.iloc[0]}"
    assert res.iloc[1] != "GOLDEN_CAPITULATION", "VETO 红牌严禁升级为黄金冰点"
    assert res.iloc[2] == "GOLDEN_CAPITULATION"


def test_v22_audit_json_and_bubble_block_on_300502():
    """验证审计 JSON 版本绑定存在，且新易盛（PB>9、2年17倍）被强行拦截黄金冰点Pro并亮红牌。"""
    from app.p8 import strategies, views

    audit_path = ROOT / "config" / "strategy_audit_v2_2.json"
    assert audit_path.exists(), "缺少 config/strategy_audit_v2_2.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["strategy_version"] == "v2.2_anti_bubble"
    assert "GC_PRO_LOWPB_ROE" in audit["strategies"]
    assert "BUBBLE_CRASH_WARN" in audit["strategies"]
    assert audit["strategies"]["GC_PRO_LOWPB_ROE"]["em_win_20"] is not None
    assert audit["strategies"]["GC_PRO_LOWPB_ROE"]["y2026_win_60"] is not None

    if not views.table_exists("v_empirical_stock_hist"):
        pytest.skip("本地缺少 v_empirical_stock_hist")
    cols = set(views.query("SELECT * FROM v_empirical_stock_hist LIMIT 0").columns)
    assert {"pb_pit", "pb_cs_pit", "pb_pct_pit", "runup2y_pit"}.issubset(cols)

    # 检验 2026-12-21 新易盛（PB=9.75 / 全A 95% / 2年 17.1倍）：严禁触发任何 GC_PRO_*，必须亮 BUBBLE_CRASH_WARN
    mr = {}
    if views.table_exists("v_market_regime"):
        mdf = views.query("SELECT * FROM v_market_regime WHERE trade_date = '2026-12-21' LIMIT 1")
        if not mdf.empty:
            mr = views.records(mdf)[0]
    sigs_map, tel_map = strategies.evaluate_stock_strategies("2026-12-21", is_replay=True, market_regime=mr, ts_codes=["300502.SZ"])
    codes = {s["code"] for s in sigs_map.get("300502.SZ", [])}
    assert not any(c.startswith("GC_PRO_") for c in codes), f"泡沫股 300502.SZ 竟触发了 GC_PRO: {codes}"
    assert "BUBBLE_CRASH_WARN" in codes, f"泡沫股 300502.SZ 未触发红牌警示: {codes}"
    assert tel_map["300502.SZ"]["runup_2y"] >= 10.0

    # 检验 2026-11-27 新易盛（20cm涨停, ret5=+37.5%）：状态机必须为 SHORT_OVERHEAT，绝非 GOLDEN_CAPITULATION
    row_1127 = views.query(
        "SELECT rhythm_code FROM v_empirical_stock_hist WHERE ts_code = '300502.SZ' AND trade_date = '2026-11-27'"
    )
    assert not row_1127.empty
    assert str(row_1127["rhythm_code"].iloc[0]) == "SHORT_OVERHEAT"
