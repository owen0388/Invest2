"""反未来函数、显式买卖单边成本、双轨冷却去重与实时/回放 PIT 一致性自动化测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.p8.strategy_shadow import (  # noqa: E402
    EXECUTION_COST_SPEC,
    apply_dedup_state,
    compute_net_return,
)


def test_split_buy_sell_cost_stock_and_etf():
    """显式买卖单边成本：股票卖出含万5印花税、买入不含；ETF双边免印花税；禁止重复扣或漏扣。"""
    # 股票：买入 10.0，卖出 11.0（毛收益 +10%）
    gross, b_rate, s_rate, net = compute_net_return(10.0, 11.0, asset_type="stock")
    assert b_rate == pytest.approx(0.00106, abs=1e-9)
    assert s_rate == pytest.approx(0.00156, abs=1e-9)
    assert gross == pytest.approx(0.10, abs=1e-9)
    expected_net = (11.0 * (1.0 - 0.00156)) / (10.0 * (1.0 + 0.00106)) - 1.0
    assert net == pytest.approx(expected_net, abs=1e-9)
    assert net < gross

    # ETF：买卖均不含印花税
    gross_e, b_e, s_e, net_e = compute_net_return(1.0, 1.1, asset_type="etf")
    assert b_e == pytest.approx(0.00106, abs=1e-9)
    assert s_e == pytest.approx(0.00106, abs=1e-9)
    assert net_e > net  # ETF 免印花税，同等毛涨幅下净收益高于个股

    # 异常价格保护
    g_bad, _, _, n_bad = compute_net_return(0.0, 10.0, asset_type="stock")
    assert g_bad is None and n_bad is None


def test_dual_track_20d_cooldown_preserves_raw_and_marks_dedup():
    """20日冷却去重必须保留全部原始触发记录，并精准标注 is_dedup_entry / streak_day / cooldown_until。"""
    cal = [f"2026-01-{d:02d}" for d in range(1, 31)] + [f"2026-02-{d:02d}" for d in range(1, 20)]

    def _row(d: str) -> dict:
        return {"signal_date": d, "strategy_code": "GC_PRO", "ts_code": "300502.SZ"}

    # Day 0: 首次触发 -> 独立入场 (streak=1)
    r0 = apply_dedup_state([_row(cal[0])], pd.DataFrame(), cal[0], cal, cooldown_days=20)
    assert len(r0) == 1
    assert r0[0]["is_dedup_entry"] is True
    assert r0[0]["streak_day"] == 1
    assert r0[0]["cooldown_until"] == cal[20]
    hist = pd.DataFrame(r0)

    # Day 1: 连续次日触发 -> 原始保留，但 is_dedup_entry=False, streak=2
    r1 = apply_dedup_state([_row(cal[1])], hist, cal[1], cal, cooldown_days=20)
    assert len(r1) == 1
    assert r1[0]["is_dedup_entry"] is False
    assert r1[0]["streak_day"] == 2
    assert r1[0]["cooldown_until"] == cal[20]
    hist = pd.concat([hist, pd.DataFrame(r1)], ignore_index=True)

    # Day 10: 冷却窗内再次触发（非连续）-> 原始保留，is_dedup_entry=False, streak=1
    r10 = apply_dedup_state([_row(cal[10])], hist, cal[10], cal, cooldown_days=20)
    assert r10[0]["is_dedup_entry"] is False
    assert r10[0]["streak_day"] == 1
    hist = pd.concat([hist, pd.DataFrame(r10)], ignore_index=True)

    # Day 20: 冷却期满重新触发 -> 允许作为新一轮独立入场 is_dedup_entry=True
    r20 = apply_dedup_state([_row(cal[20])], hist, cal[20], cal, cooldown_days=20)
    assert r20[0]["is_dedup_entry"] is True
    assert r20[0]["streak_day"] == 1
    assert r20[0]["cooldown_until"] == cal[40]
    hist = pd.concat([hist, pd.DataFrame(r20)], ignore_index=True)

    # 双轨核对：原始 4 条完整保留，去重独立事件 2 条
    assert len(hist) == 4
    assert int(hist["is_dedup_entry"].sum()) == 2


def test_pit_financial_no_lookahead_and_first_disclosure_priority():
    """财报公告日防未来函数 + 事后更正记录(update_flag=1)不得覆盖原始历史披露。"""
    fin = pd.DataFrame([
        # 2025年报在 2026-04-20 首次披露 ROE=12.0，2026-06-15 更正为 ROE=9.0
        {"ts_code": "000001.SZ", "end_date": "2025-12-31", "ann_date": "2026-04-20", "update_flag": "0", "roe_yearly": 12.0},
        {"ts_code": "000001.SZ", "end_date": "2025-12-31", "ann_date": "2026-06-15", "update_flag": "1", "roe_yearly": 9.0},
        # 2024年报在 2025-04-15 披露 ROE=15.0
        {"ts_code": "000001.SZ", "end_date": "2024-12-31", "ann_date": "2025-04-15", "update_flag": "0", "roe_yearly": 15.0},
    ])
    fin["_uflag"] = fin["update_flag"].astype(str)
    # 复现 empirical.py 的首次披露优先去重 + merge_asof(backward)
    pit = fin.sort_values(["ts_code", "end_date", "ann_date", "_uflag"]).drop_duplicates(["ts_code", "end_date"], keep="first")
    pit["ann_dt"] = pd.to_datetime(pit["ann_date"])
    pit = pit.sort_values(["ann_dt", "ts_code"])

    days = pd.DataFrame({
        "ts_code": ["000001.SZ", "000001.SZ", "000001.SZ"],
        "trade_date": ["2026-04-19", "2026-04-20", "2026-05-10"],
    })
    days["trade_dt"] = pd.to_datetime(days["trade_date"])
    merged = pd.merge_asof(days.sort_values("trade_dt"), pit[["ts_code", "ann_dt", "roe_yearly"]], left_on="trade_dt", right_on="ann_dt", by="ts_code", direction="backward")
    by_d = dict(zip(merged["trade_date"], merged["roe_yearly"]))

    # 2026-04-19 尚未公告 2025 年报，只能看到 2024 年报 ROE=15.0（不得用 end_date=2025-12-31 偷看！）
    assert by_d["2026-04-19"] == pytest.approx(15.0)
    # 2026-04-20 公告当日及 2026-05-10（早于6月更正），必须看到首次披露 12.0，绝不能被 6 月更正覆盖成 9.0！
    assert by_d["2026-04-20"] == pytest.approx(12.0)
    assert by_d["2026-05-10"] == pytest.approx(12.0)


def test_futures_rollover_causal_no_future_leak():
    """期货换月复权：换月日贴水不造成假暴跌，且修改未来价格绝不影响历史信号。"""
    def _calc(px_list: list[float], pre_close_list: list[float]) -> pd.DataFrame:
        df = pd.DataFrame({"px": px_list, "pre_close": pre_close_list})
        prev_px = df["px"].shift(1)
        ref = df["pre_close"].where(df["pre_close"].notna() & (df["pre_close"] > 0), prev_px)
        df["ret1"] = (df["px"] / ref - 1.0).where(prev_px.notna()).clip(-0.25, 0.25)
        df["adj"] = (1.0 + df["ret1"].fillna(0.0)).cumprod()
        df["ret5"] = df["adj"] / df["adj"].shift(5) - 1.0
        return df

    # 模拟多晶硅 2701->2704 换月：前6日连续小涨，第7日换月合约价从 35065 跳到 33800 但新合约昨收 33460（实涨+1.02%）
    px_a = [32000, 32500, 33000, 33500, 34200, 35065, 33800, 34000]
    pc_a = [np.nan, 32000, 32500, 33000, 33500, 34200, 33460, 33800]
    res_a = _calc(px_a, pc_a)
    assert res_a["ret1"].iloc[6] == pytest.approx(33800 / 33460 - 1.0, abs=1e-6)
    assert res_a["ret1"].iloc[6] > 0  # 绝不是假下跌 -3.61%

    # 篡改最后一天（未来日）价格，验证前 7 天复权序列和 ret5 零变化（严格因果无未来函数）
    px_b = px_a[:-1] + [99999.0]
    res_b = _calc(px_b, pc_a)
    assert np.allclose(res_a["adj"].iloc[:7], res_b["adj"].iloc[:7], equal_nan=True)
    assert np.allclose(res_a["ret5"].iloc[:7], res_b["ret5"].iloc[:7], equal_nan=True)


def test_live_vs_replay_pit_strategy_parity():
    """验收目标：当 p8_empirical_stock 与 p8_empirical_stock_hist 均含 PIT 列时，同一交易日实时与回放的 PIT 策略集必须 100% 一致。"""
    from app.p8 import strategies, views

    if not (views.table_exists("v_empirical_stock") and views.table_exists("v_empirical_stock_hist")):
        pytest.skip("本地尚未构建 empirical 视图")
    live_cols = set(views.query("SELECT * FROM v_empirical_stock LIMIT 0").columns)
    hist_cols = set(views.query("SELECT * FROM v_empirical_stock_hist LIMIT 0").columns)
    if "dv_pit" not in live_cols or "dv_pit" not in hist_cols:
        pytest.skip("等待下一次 snapshot 构建生成 dv_pit/elg5_pit/roe_pit 后自动启用 100% 一致性断言")

    m = views.query("SELECT max(trade_date) AS d FROM v_empirical_stock")
    anchor = str(m["d"].iloc[0])[:10]
    mr = {}
    if views.table_exists("v_market_regime"):
        mdf = views.query("SELECT * FROM v_market_regime WHERE trade_date = ? LIMIT 1", [anchor])
        if not mdf.empty:
            mr = views.records(mdf)[0]

    # 抽样前 300 只（含所有黄金冰点 + 高股息 + 头部个股）逐股逐策略对账
    sample_df = views.query(
        "SELECT ts_code FROM v_empirical_stock WHERE trade_date = ? "
        "ORDER BY (CASE WHEN rhythm_code = 'GOLDEN_CAPITULATION' THEN 0 ELSE 1 END), ts_code LIMIT 300",
        [anchor],
    )
    codes = [str(x) for x in sample_df["ts_code"].tolist()]
    live_sigs, _ = strategies.evaluate_stock_strategies(anchor, is_replay=False, market_regime=mr, ts_codes=codes)
    rep_sigs, _ = strategies.evaluate_stock_strategies(anchor, is_replay=True, market_regime=mr, ts_codes=codes)

    mismatches = []
    for c in codes:
        # 仅比对非 realtime_only 的 PIT 策略集合
        l_set = {s["code"] for s in live_sigs.get(c, []) if not s.get("realtime_only")}
        r_set = {s["code"] for s in rep_sigs.get(c, []) if not s.get("realtime_only")}
        if l_set != r_set:
            mismatches.append((c, sorted(l_set), sorted(r_set)))
    assert not mismatches, f"实时与回放 PIT 策略出现不一致（前5例）: {mismatches[:5]}"
