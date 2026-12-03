"""P8.5 驾驶舱：规则边界、状态区互斥、以及「绕开快照代码」的独立重算。

最重要的一组是 ``TestIndependentRecompute``：从底层表按 DESIGN 的定义重新实现一遍，
与落库快照逐字段比对。它不是「再调一次同一个函数」，而是另写一套实现——
只有这样，才能证明快照里的数字确实由 5+4 规则算出来，而不是被某处硬编码写死。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db.lake import read_dataset
from app.p8 import cockpit as ck
from app.p8.style import style_map


# ---------------------------------------------------------------- 纯函数边界
def _m(**kw):
    base = {
        "style": "cyclical", "q_pb": 0.10, "q_ep": 0.50, "q_dv": 0.50,
        "q_amt_share": 0.10, "q_mf": 0.90, "q_margin": 0.50,
        "close_over_ma20": True, "ma20_rising": True,
        "above_ma20_ratio": 0.60, "above_ma20_chg10": 0.0,
        "ret20_pct": 0.50, "ma60_dev_pct": 0.50,
        "near_20d_high": False, "breadth_dd20": 0.0,
        "leader_ret5": 0.02, "in_pool": False,
    }
    base.update(kw)
    return base


class TestValuationCondition:
    def test_cyclical_boundary_inclusive(self):
        assert ck.evaluate(_m(style="cyclical", q_pb=0.20))["cond_val_low"] is True
        assert ck.evaluate(_m(style="cyclical", q_pb=0.2001))["cond_val_low"] is False

    def test_dividend_needs_both_pb_and_dv(self):
        assert ck.evaluate(_m(style="dividend", q_pb=0.20, q_dv=0.70))["cond_val_low"] is True
        # 便宜但股息不够 → 不达标
        assert ck.evaluate(_m(style="dividend", q_pb=0.20, q_dv=0.69))["cond_val_low"] is False
        # 股息够但贵 → 不达标
        assert ck.evaluate(_m(style="dividend", q_pb=0.26, q_dv=0.90))["cond_val_low"] is False

    def test_growth_allows_ep_or_pb(self):
        assert ck.evaluate(_m(style="growth", q_ep=0.70, q_pb=0.90))["cond_val_low"] is True
        assert ck.evaluate(_m(style="growth", q_ep=0.10, q_pb=0.25))["cond_val_low"] is True
        assert ck.evaluate(_m(style="growth", q_ep=0.10, q_pb=0.26))["cond_val_low"] is False

    def test_missing_is_false_not_default_true(self):
        """缺数据一律判 False——绝不能「缺失即通过」，那是给垃圾板块开绿灯。"""
        r = ck.evaluate(_m(style="growth", q_ep=None, q_pb=None))
        assert r["cond_val_low"] is False
        r2 = ck.evaluate(_m(q_amt_share=None))
        assert r2["cond_crowd_low"] is False
        r3 = ck.evaluate(_m(q_mf=None))
        assert r3["cond_flow_ok"] is False

    def test_unknown_style_is_false(self):
        assert ck.evaluate(_m(style=None))["cond_val_low"] is False


class TestOtherConditions:
    def test_crowd_boundary(self):
        assert ck.evaluate(_m(q_amt_share=0.25))["cond_crowd_low"] is True
        assert ck.evaluate(_m(q_amt_share=0.2501))["cond_crowd_low"] is False

    def test_trend_needs_both_close_and_slope(self):
        assert ck.evaluate(_m(close_over_ma20=True, ma20_rising=False))["cond_trend_turn"] is False
        assert ck.evaluate(_m(close_over_ma20=False, ma20_rising=True))["cond_trend_turn"] is False

    def test_breadth_level_or_gain(self):
        assert ck.evaluate(_m(above_ma20_ratio=0.40, above_ma20_chg10=0.0))["cond_breadth_up"] is True
        assert ck.evaluate(_m(above_ma20_ratio=0.20, above_ma20_chg10=0.15))["cond_breadth_up"] is True
        assert ck.evaluate(_m(above_ma20_ratio=0.20, above_ma20_chg10=0.149))["cond_breadth_up"] is False

    def test_flow_blocked_by_leader_drop(self):
        """资金分位高但触发龙头反杀时，「资金未背离」不算达标。"""
        assert ck.evaluate(_m(q_mf=0.90, leader_ret5=0.0))["cond_flow_ok"] is True
        r = ck.evaluate(_m(q_mf=0.90, leader_ret5=-0.06))
        assert r["flag_leader_drop"] is True
        assert r["cond_flow_ok"] is False

    def test_margin_plus_weak_flow_triggers_leader_flag(self):
        r = ck.evaluate(_m(q_margin=0.86, q_mf=0.20, leader_ret5=0.01))
        assert r["flag_leader_drop"] is True


class TestRiskFlags:
    def test_crowd_high_boundary(self):
        assert ck.evaluate(_m(q_amt_share=0.90))["flag_crowd_high"] is True
        assert ck.evaluate(_m(q_amt_share=0.8999))["flag_crowd_high"] is False

    def test_accel_either_metric(self):
        assert ck.evaluate(_m(ret20_pct=0.90, ma60_dev_pct=0.1))["flag_accel_high"] is True
        assert ck.evaluate(_m(ret20_pct=0.1, ma60_dev_pct=0.95))["flag_accel_high"] is True
        assert ck.evaluate(_m(ret20_pct=0.1, ma60_dev_pct=0.1))["flag_accel_high"] is False

    def test_breadth_divergence_needs_both(self):
        assert ck.evaluate(_m(near_20d_high=True, breadth_dd20=0.10))["flag_breadth_div"] is True
        # 价格新高但广度没掉 → 不是背离
        assert ck.evaluate(_m(near_20d_high=True, breadth_dd20=0.05))["flag_breadth_div"] is False
        # 广度掉了但价格不在高位 → 不是背离
        assert ck.evaluate(_m(near_20d_high=False, breadth_dd20=0.50))["flag_breadth_div"] is False


class TestZonePriority:
    def test_two_red_flags_beat_everything(self):
        r = ck.evaluate(_m(q_amt_share=0.95, ret20_pct=0.95))
        assert r["risk_level"] == 50.0
        assert r["zone_label"] == ck.ZONE_RISK

    def test_right_side_requires_readiness_and_trend(self):
        r = ck.evaluate(_m())  # 5 条全中 → 100%
        assert r["opportunity_readiness"] == 100.0
        assert r["zone_label"] == ck.ZONE_RIGHT

    def test_right_side_downgraded_when_trend_missing(self):
        r = ck.evaluate(_m(close_over_ma20=False))
        assert r["zone_label"] == ck.ZONE_LEFT

    def test_left_side_needs_both_val_and_crowd(self):
        # 只有估值便宜、筹码不冷清 → 不是左侧击球
        r = ck.evaluate(_m(q_amt_share=0.60, close_over_ma20=False, ma20_rising=False,
                           above_ma20_ratio=0.10, above_ma20_chg10=-0.2, q_mf=0.10))
        assert r["zone_label"] != ck.ZONE_LEFT

    def test_edge_when_single_reason(self):
        r = ck.evaluate(_m(q_pb=0.10, q_amt_share=0.60, close_over_ma20=True, ma20_rising=True,
                           above_ma20_ratio=0.30, above_ma20_chg10=-0.2, q_mf=0.10))
        # 2 条达标（估值 + 趋势）→ 40%，落入临界观察
        assert r["opportunity_readiness"] == 40.0
        assert r["zone_label"] == ck.ZONE_EDGE

    def test_trend_zone_only_when_in_pool(self):
        # 只满足趋势一条（20%），且没有红牌 → 在池才是「趋势持有」，否则常态观望
        quiet = dict(q_pb=0.90, q_amt_share=0.60, q_mf=0.10, above_ma20_ratio=0.10,
                     above_ma20_chg10=0.0, close_over_ma20=True, ma20_rising=True)
        assert ck.evaluate(_m(**quiet, in_pool=True))["zone_label"] == ck.ZONE_TREND
        assert ck.evaluate(_m(**quiet, in_pool=False))["zone_label"] == ck.ZONE_NORMAL

    def test_single_red_flag_goes_edge_not_normal(self):
        """单条红牌（风险度 25）按规则进「临界观察」，不是常态——这是刻意的盯防设计。"""
        r = ck.evaluate(_m(q_amt_share=0.95, q_pb=0.90, q_mf=0.10, above_ma20_ratio=0.10,
                           above_ma20_chg10=0.0))
        assert r["risk_level"] == 25.0
        assert r["zone_label"] == ck.ZONE_EDGE

    def test_zone_always_in_known_set(self):
        for kwargs in ({}, {"q_pb": 0.9}, {"ret20_pct": 0.99}, {"in_pool": True}):
            assert ck.evaluate(_m(**kwargs))["zone_label"] in ck.ZONE_ORDER


class TestHumanize:
    def test_texts_never_empty(self):
        for kwargs in ({}, {"q_pb": 0.95}, {"q_pb": None, "q_ep": None}, {"ret20_pct": 0.99}):
            m = _m(**kwargs)
            ev = ck.evaluate(m)
            txt = ck.humanize(m, ev)
            for k in ("met_conditions", "missing_conditions", "wait_for_trigger"):
                assert txt[k] and len(txt[k]) > 4, f"{k} 为空"
            assert "投资建议" not in txt["wait_for_trigger"]

    def test_gap_mentions_number(self):
        m = _m(q_pb=0.40)
        ev = ck.evaluate(m)
        txt = ck.humanize(m, ev)
        assert "PB分位" in txt["missing_conditions"]
        assert "需 ≤20%" in txt["missing_conditions"]

    def test_full_pass_says_so(self):
        m = _m()
        txt = ck.humanize(m, ck.evaluate(m))
        assert "全部达标" in txt["missing_conditions"]


# ---------------------------------------------------------------- 落库快照
def _snap() -> pd.DataFrame:
    df = ck.load_snapshot()
    if df.empty:
        pytest.skip("驾驶舱快照未生成")
    return df


class TestSnapshot:
    def test_covers_all_boards(self):
        snap = _snap()
        boards = read_dataset("p8_board_rank", "research", date_col="trade_date")
        assert len(snap) == len(boards)
        assert set(snap["board_id"]) == set(boards["board_id"])

    def test_no_missing_style_or_zone(self):
        snap = _snap()
        assert snap["style"].isna().sum() == 0
        assert set(snap["zone_label"]) <= set(ck.ZONE_ORDER)

    def test_scores_are_explainable_by_booleans(self):
        """机会度必须严格等于「5 条通过数 ×20%」，风险度同理——不允许出现无法解释的分。"""
        snap = _snap()
        opp = snap[list(ck.OPP_KEYS)].astype(bool).sum(axis=1) / 5 * 100
        risk = snap[list(ck.RISK_KEYS)].astype(bool).sum(axis=1) / 4 * 100
        assert np.allclose(opp, snap["opportunity_readiness"], atol=0.01)
        assert np.allclose(risk, snap["risk_level"], atol=0.01)

    def test_zone_matches_priority(self):
        snap = _snap()
        for r in snap.to_dict("records"):
            opps = {k: bool(r[k]) for k in ck.OPP_KEYS}
            expect = ck._zone(opps, r["risk_level"], r["opportunity_readiness"], bool(r["in_pool"]))
            assert r["zone_label"] == expect, f"{r['board_id']} 状态区与优先级不符"

    def test_leader_coverage_is_not_pool_only(self):
        """红牌 4 依赖 leader 收益；若只读 W-buffer 在池快照，覆盖率会低到 ~2%，
        这条红牌就形同虚设。要求至少 80% 的板块能算出 leader 中位收益。"""
        snap = _snap()
        cov = float(snap["leader_ret5"].notna().mean())
        assert cov >= 0.80, f"leader 覆盖率仅 {cov:.1%}，疑似退回只读在池快照"

    def test_texts_present(self):
        snap = _snap()
        for c in ("met_conditions", "missing_conditions", "wait_for_trigger"):
            assert snap[c].fillna("").str.len().gt(4).all()


# ---------------------------------------------------------------- 独立重算
def _avg_rank_pct(hist: list[float], x: float) -> float | None:
    """复刻 as-of 分位（平均秩口径），但不调用生产代码。

    生产实现是 ``rolling(250, min_periods=...).rank(pct=True)``，
    不是全历史 expanding——两者在长历史上会差出几个百分点，
    恰好卡在 0.90 阈值附近时就会让「独立重算」与快照对不上。
    这里只取最后 ``ROLLING_WINDOW`` 个观测，与生产同窗口。
    """
    if len(hist) < ck.EXPANDING_MIN_PERIODS:
        return None
    hist = hist[-ck.ROLLING_WINDOW:]
    n = len(hist)
    lt = sum(1 for v in hist if v < x)
    eq = sum(1 for v in hist if v == x)
    return (lt + (eq + 1) / 2.0) / n


def _recompute(board_id: str, day: str) -> dict:
    """完全独立地按 DESIGN 定义重算一个板块的 5+4 与状态区。"""
    t = ck.THRESHOLDS
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    s = trend[trend["board_id"] == board_id].sort_values("trade_date").reset_index(drop=True)
    s["close"] = pd.to_numeric(s["close"], errors="coerce")
    s["ma20"] = pd.to_numeric(s["ma20"], errors="coerce")
    s["ma60"] = pd.to_numeric(s["ma60"], errors="coerce")
    s["ret20"] = pd.to_numeric(s["ret20"], errors="coerce")
    i = int(s.index[s["trade_date"] == day][0])

    close = s.loc[i, "close"]
    ma20 = s.loc[i, "ma20"]
    ma20_5 = s.loc[i - 5, "ma20"] if i >= 5 else np.nan
    ret20 = s.loc[i, "ret20"]
    ma60_dev = close / s.loc[i, "ma60"] - 1.0

    ret20_pct = _avg_rank_pct([v for v in s.loc[:i, "ret20"] if pd.notna(v)], ret20) if pd.notna(ret20) else None
    devs = [c / m - 1.0 for c, m in zip(s.loc[:i, "close"], s.loc[:i, "ma60"]) if pd.notna(c) and pd.notna(m)]
    dev_pct = _avg_rank_pct(devs, ma60_dev) if pd.notna(ma60_dev) else None

    win20 = s.loc[max(0, i - 19):i, "close"]
    near_high = bool(pd.notna(close) and close >= float(win20.max()) * (1 - t["near_high_gap"]))

    b = read_dataset("board_breadth", "research", date_col="trade_date")
    bs = b[b["board_id"] == board_id].sort_values("trade_date").reset_index(drop=True)
    bs["r"] = pd.to_numeric(bs["above_ma20_ratio"], errors="coerce")
    j = int(bs.index[bs["trade_date"] == day][0])
    above = float(bs.loc[j, "r"]) if pd.notna(bs.loc[j, "r"]) else None
    chg10 = above - float(bs.loc[j - 10, "r"]) if (above is not None and j >= 10 and pd.notna(bs.loc[j - 10, "r"])) else None
    peak20 = float(bs.loc[max(0, j - 19):j, "r"].max())
    dd20 = peak20 - above if above is not None else None

    d = read_dataset("board_dimension", "research", start=day, end=day, date_col="trade_date")
    row = d[d["board_id"] == board_id]
    q = {c: (float(row[c].iloc[0]) if len(row) and pd.notna(row[c].iloc[0]) else None)
         for c in ("q_pb", "q_ep", "q_dv", "q_amt_share", "q_mf", "q_margin")}

    # leader 近 5 日中位（复权）：角色标签按 P7 冻结规则现算，不用被测的快照列
    from app.research.backtest import BtContext
    from app.research.roles import build_role_snapshot

    ctx = BtContext.build(with_etf=False)
    sel = pd.DataFrame([{"rebalance_date": day, "next_date": day, "board_list": [board_id]}])
    roles = build_role_snapshot(sel, calendar=ctx.dates)
    leader_ret5 = None
    if not roles.empty:
        lead = roles[roles["is_leader"].fillna(False).astype(bool)]
        if not lead.empty:
            codes = set(lead["ts_code"].astype(str))
            start = (pd.Timestamp(day) - pd.Timedelta(days=40)).strftime("%Y-%m-%d")
            px = read_dataset("stock_daily", "normalized", start=start, end=day, date_col="trade_date")
            adj = read_dataset("stock_adj_factor", "normalized", start=start, end=day, date_col="trade_date")
            px = px[px["ts_code"].isin(codes)][["ts_code", "trade_date", "close"]].copy()
            px["close"] = pd.to_numeric(px["close"], errors="coerce")
            adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]].copy()
            adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")
            m = px.merge(adj, on=["ts_code", "trade_date"], how="left").sort_values(["ts_code", "trade_date"])
            m["adj_factor"] = m.groupby("ts_code")["adj_factor"].ffill().fillna(1.0)
            m["px"] = m["close"] * m["adj_factor"]
            rets = []
            for _c, g in m.groupby("ts_code"):
                tail = g.tail(6)
                if len(tail) == 6 and float(tail["px"].iloc[0]) > 0:
                    rets.append(float(tail["px"].iloc[-1]) / float(tail["px"].iloc[0]) - 1.0)
            if rets:
                leader_ret5 = float(np.median(rets))

    style = style_map().get(board_id)
    if style == "cyclical":
        cond_val = q["q_pb"] is not None and q["q_pb"] <= t["pb_low_cyclical"]
    elif style == "dividend":
        cond_val = (q["q_pb"] is not None and q["q_pb"] <= t["pb_low_dividend"]
                    and q["q_dv"] is not None and q["q_dv"] >= t["dv_high_dividend"])
    else:
        cond_val = ((q["q_ep"] is not None and q["q_ep"] >= t["ep_high_growth"])
                    or (q["q_pb"] is not None and q["q_pb"] <= t["pb_low_growth"]))
    cond_crowd = q["q_amt_share"] is not None and q["q_amt_share"] <= t["amt_share_low"]
    cond_trend = bool(close > ma20 and ma20 > ma20_5)
    cond_breadth = (above is not None and above >= t["breadth_up"]) or (
        above is not None and chg10 is not None and chg10 >= t["breadth_gain10"])
    flag_leader = (leader_ret5 is not None and leader_ret5 < t["leader_drop5"]) or (
        q["q_margin"] is not None and q["q_margin"] >= t["margin_high"]
        and q["q_mf"] is not None and q["q_mf"] <= t["mf_low"])
    cond_flow = (q["q_mf"] is not None and q["q_mf"] >= t["mf_ok"]) and not flag_leader

    flags = {
        "flag_crowd_high": q["q_amt_share"] is not None and q["q_amt_share"] >= t["crowd_high"],
        "flag_accel_high": ((ret20_pct is not None and ret20_pct >= t["accel_pct"])
                            or (dev_pct is not None and dev_pct >= t["accel_pct"])),
        "flag_breadth_div": near_high and dd20 is not None and dd20 >= t["breadth_div_drop"],
        "flag_leader_drop": flag_leader,
    }
    opps = {"cond_val_low": bool(cond_val), "cond_crowd_low": bool(cond_crowd),
            "cond_trend_turn": bool(cond_trend), "cond_breadth_up": bool(cond_breadth),
            "cond_flow_ok": bool(cond_flow)}
    return {
        "opps": opps, "flags": flags,
        "opportunity_readiness": round(sum(opps.values()) / 5 * 100, 2),
        "risk_level": round(sum(flags.values()) / 4 * 100, 2),
        "leader_ret5": leader_ret5,
    }


class TestIndependentRecompute:
    def test_three_zones_match(self):
        snap = _snap()
        day = str(snap["trade_date"].iloc[0])
        picked = []
        for zone in (ck.ZONE_RIGHT, ck.ZONE_LEFT, ck.ZONE_RISK):
            sub = snap[snap["zone_label"] == zone]
            if not sub.empty:
                picked.append(sub.iloc[0])
        assert len(picked) >= 2, "不同状态区样本不足，无法抽查"

        for row in picked:
            got = _recompute(row["board_id"], day)
            assert got["opps"] == {k: bool(row[k]) for k in ck.OPP_KEYS}, f"{row['board_id']} 机会条件不符"
            assert got["flags"] == {k: bool(row[k]) for k in ck.RISK_KEYS}, f"{row['board_id']} 红牌不符"
            assert abs(got["opportunity_readiness"] - float(row["opportunity_readiness"])) < 0.01
            assert abs(got["risk_level"] - float(row["risk_level"])) < 0.01
            expect_zone = ck._zone(got["opps"], got["risk_level"], got["opportunity_readiness"],
                                   bool(row["in_pool"]))
            assert expect_zone == row["zone_label"]


class TestUpstreamReadOnly:
    def test_compute_does_not_touch_upstream(self):
        """驾驶舱只读上游：算一遍前后，关键表指纹必须逐字节一致。"""
        from app.research.findings import table_fingerprint

        names = [("board_trend", "research", "trade_date"),
                 ("board_dimension", "research", "trade_date"),
                 ("composite", "findings", "trade_date"),
                 ("p7_role_snapshot", "research", "trade_date")]
        before = {}
        for n, layer, dc in names:
            df = read_dataset(n, layer, date_col=dc)
            if not df.empty:
                before[n] = table_fingerprint(df)
        ck.compute_cockpit(persist=False)
        for n, layer, dc in names:
            df = read_dataset(n, layer, date_col=dc)
            if df.empty:
                continue
            assert table_fingerprint(df) == before[n], f"{n} 被驾驶舱改动了"
