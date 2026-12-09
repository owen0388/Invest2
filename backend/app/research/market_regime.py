"""7.5 年全市场宏观水温、牛熊周期与滚动 20 日活体胜率快照（严格无未来函数）。

输出数据集：``data/research/p8_market_regime/year=YYYY/part.parquet``（每日 1 行，约 1,800+ 行）。
供驾驶舱（板块）、产业链总览、个股全榜顶部展示，并随 4 类详情页历史走势图点击逐日联动回看。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from ..db.lake import layer_dir, replace_year_partition


def _safe_float(v: Any) -> float | None:
    if v is None or pd.isna(v):
        return None
    f = float(v)
    return f if np.isfinite(f) else None


def _build_strategy_hint(row: pd.Series) -> tuple[str, str]:
    """根据 7.5 年实证宏观锚点，生成当天的策略适用度评级与一句话操作提示。"""
    mkt = str(row.get("mkt_regime_code") or "RANGE")
    vol_pct = _safe_float(row.get("amt_pct250"))
    pb_pct = _safe_float(row.get("pb_pct750"))
    mrg = _safe_float(row.get("rzye_chg20_pct"))
    panic = _safe_float(row.get("panic_ratio")) or 0.0
    overheat = _safe_float(row.get("overheat_ratio")) or 0.0
    r_win = _safe_float(row.get("roll20_right_win5"))
    o_win = _safe_float(row.get("roll20_overheat_win5"))

    parts: list[str] = []
    tone = "normal"

    # 1. 极端共振信号优先
    if pb_pct is not None and pb_pct <= 0.25 and panic >= 0.65:
        tone = "left"
        parts.append("全A低估(PB≤25%) + 系统性恐慌(≥65%)共振：7.5年黄金冰点T+20胜率91.6%，重手左侧抄底窗口")
    elif panic >= 0.65:
        tone = "left"
        parts.append(f"系统性恐慌出清(空头+冰点占比 {panic*100:.0f}%)：优先关注黄金冰点与左侧试错，切忌杀跌")
    elif overheat >= 0.30:
        tone = "risk"
        parts.append(f"系统性短期过热(急涨占比 {overheat*100:.0f}%)：严禁追高，已有盈利分批兑现")
    else:
        if mkt == "BEAR" and vol_pct is not None and vol_pct <= 0.25:
            tone = "edge"
            parts.append(f"空头趋势 + 极度地量({vol_pct*100:.1f}%分位)：地量右侧历史胜率仅45.6%，建议控仓静待放量或系统性冰点")
        elif mkt == "BEAR":
            tone = "edge"
            parts.append("空头趋势：只做极致冰点反抽，降低右侧追涨频率")
        elif mkt == "RANGE":
            tone = "right"
            parts.append("震荡过渡市：温和右侧与左侧试错均为甜蜜期（7.5年T+20胜率59%~63%），买阴不买阳")
        else:
            tone = "right"
            parts.append("多头趋势：顺势做右侧温和主线，牛市切忌抄逆势暴跌股")

    if pb_pct is not None and pb_pct <= 0.25 and not (panic >= 0.65):
        parts.append(f"全A PB处于{pb_pct*100:.1f}%低估区（抄底安全垫极厚）")
    elif pb_pct is not None and pb_pct <= 0.30 and panic < 0.65:
        parts.append(f"全A PB({pb_pct*100:.1f}%)逼近25%低估线")

    if mrg is not None:
        if mrg < -2.0:
            parts.append(f"两融去杠杆({mrg:+.1f}%)利于冰点出清")
        elif mrg > 2.0:
            parts.append(f"两融加杠杆({mrg:+.1f}%)期左侧试错胜率低、追高易挨砸")

    if o_win is not None and o_win >= 0.60:
        parts.append(f"⚠ 近期追高胜率达{o_win*100:.0f}%，警惕追高断头铡反转")
    elif r_win is not None and r_win >= 0.60:
        parts.append(f"近期右侧活体胜率{r_win*100:.0f}%（顺风期）")
    elif r_win is not None and r_win < 0.40:
        parts.append(f"近期右侧活体胜率仅{r_win*100:.0f}%（逆风期宜降仓）")

    return tone, "；".join(parts) + "。"


def _capitulation_grade(pb_pct: float | None, panic: float) -> tuple[str, str]:
    """给出当日冰点抄底的宏观共振分级与样式 tone。"""
    if pb_pct is not None and pb_pct <= 0.25 and panic >= 0.65:
        return "★ 超级低估共振冰点（T+20胜率91.6%）", "left"
    if pb_pct is not None and pb_pct <= 0.25:
        return "★ 全A低估冰点（T+5胜率85.2%）", "left"
    if panic >= 0.65:
        return "★ 系统性共振冰点（T+20胜率77.0%）", "left"
    if panic < 0.30:
        return "结构性错杀冰点（低恐慌环境）", "trend"
    return "⚠ 常态区局部冰点（30%~65%谨慎轻仓）", "edge"


def build_market_regime_snapshot(anchor_date: str | None = None, *, persist: bool = True) -> dict[str, Any]:
    """构建每日宏观水温 + 滚动 20 日活体胜率全历史表（严格无未来函数）。"""
    emp_dir = layer_dir("research") / "p8_empirical_board_hist"
    trend_dir = layer_dir("research") / "board_trend"
    idx_dir = layer_dir("normalized") / "index_daily"
    if not emp_dir.exists() or not trend_dir.exists() or not idx_dir.exists():
        return {"status": "skipped", "reason": "missing upstream datasets", "rows": 0}

    con = duckdb.connect(database=":memory:")
    con.execute("SET threads TO 4")

    # 1. 板块每日节奏 + T+5 实盘兑现（严格向后偏移 5 个交易日才计入已知活体胜率！）
    emp_glob = (emp_dir / "**" / "*.parquet").as_posix()
    trend_glob = (trend_dir / "**" / "*.parquet").as_posix()
    boards = con.execute(
        f"""
        WITH b AS (
            SELECT h.trade_date, h.board_id, h.rhythm_code, t.close
            FROM read_parquet('{emp_glob}') h
            JOIN read_parquet('{trend_glob}') t
              USING (trade_date, board_id)
            WHERE t.close IS NOT NULL AND t.close > 0
        )
        SELECT trade_date, board_id, rhythm_code,
               (lead(close, 5) OVER w / close - 1) AS fwd5
        FROM b
        WINDOW w AS (PARTITION BY board_id ORDER BY trade_date)
        ORDER BY trade_date, board_id
        """
    ).df()
    if boards.empty:
        return {"status": "empty", "rows": 0}

    # 当日全市场广度水温（175 板块分布，严格当日可见）
    daily = (
        boards.groupby("trade_date")
        .agg(
            n_boards=("board_id", "count"),
            panic_cnt=("rhythm_code", lambda s: int(s.isin(["BEAR_WEAK", "CAPITULATION", "GOLDEN_CAPITULATION"]).sum())),
            cap_cnt=("rhythm_code", lambda s: int(s.isin(["CAPITULATION", "GOLDEN_CAPITULATION"]).sum())),
            left_cnt=("rhythm_code", lambda s: int((s == "LEFT_TRIAL").sum())),
            right_cnt=("rhythm_code", lambda s: int((s == "RIGHT_SWEET").sum())),
            overheat_cnt=("rhythm_code", lambda s: int((s == "SHORT_OVERHEAT").sum())),
        )
        .sort_index()
    )
    daily["panic_ratio"] = daily["panic_cnt"] / daily["n_boards"].clip(lower=1)
    daily["overheat_ratio"] = daily["overheat_cnt"] / daily["n_boards"].clip(lower=1)

    # 滚动 20 日已知活体 T+5 胜率 & 中位数（shift(5) 保证只统计 T+5 已到期的交易！）
    for key, codes in [
        ("right", ["RIGHT_SWEET"]),
        ("left", ["LEFT_TRIAL"]),
        ("cap", ["CAPITULATION", "GOLDEN_CAPITULATION"]),
        ("overheat", ["SHORT_OVERHEAT"]),
    ]:
        sub = boards[boards["rhythm_code"].isin(codes)]
        dstat = (
            sub.groupby("trade_date")
            .agg(
                cnt=("fwd5", lambda s: int(s.notna().sum())),
                wins=("fwd5", lambda s: int((s > 0).sum())),
                crash=("fwd5", lambda s: int((s <= -0.05).sum())),
                med=("fwd5", "median"),
            )
            .reindex(daily.index)
        )
        # 严格滞后 5 个交易日，确保 T 日只使用 T-5 及以前发出、且在 T 日或之前已到期验证的信号
        cnt_s = dstat["cnt"].fillna(0).shift(5).rolling(20, min_periods=1).sum()
        wins_s = dstat["wins"].fillna(0).shift(5).rolling(20, min_periods=1).sum()
        crash_s = dstat["crash"].fillna(0).shift(5).rolling(20, min_periods=1).sum()
        med_s = dstat["med"].shift(5).rolling(20, min_periods=1).median()

        daily[f"roll20_{key}_n"] = cnt_s.fillna(0).astype(int)
        daily[f"roll20_{key}_win5"] = np.where(cnt_s >= 3, wins_s / cnt_s.clip(lower=1), np.nan)
        daily[f"roll20_{key}_med5"] = np.where(cnt_s >= 3, med_s, np.nan)
        daily[f"roll20_{key}_crash5"] = np.where(cnt_s >= 3, crash_s / cnt_s.clip(lower=1), np.nan)

    # 2. 宏观指标（宽基指数 + 全市场成交额 + 全A中位数PB + 两融余额）
    idx_glob = (idx_dir / "**" / "*.parquet").as_posix()
    basic_dir = layer_dir("normalized") / "stock_daily_basic"
    sd_dir = layer_dir("normalized") / "stock_daily"
    mrg_dir = layer_dir("normalized") / "margin_detail"

    idx_df = con.execute(
        f"""
        WITH idx AS (
            SELECT trade_date,
                   max(CASE WHEN ts_code='000300.SH' THEN close END) AS hs300_close,
                   max(CASE WHEN ts_code='000985.CSI' THEN close END) AS csi_all_close
            FROM read_parquet('{idx_glob}')
            WHERE ts_code IN ('000300.SH', '000985.CSI')
            GROUP BY 1
        )
        SELECT trade_date, hs300_close, csi_all_close,
               avg(hs300_close) OVER (ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS hs300_ma60,
               (hs300_close / lag(hs300_close, 20) OVER (ORDER BY trade_date) - 1) -
               (csi_all_close / lag(csi_all_close, 20) OVER (ORDER BY trade_date) - 1) AS large_vs_all_20d
        FROM idx
        ORDER BY trade_date
        """
    ).df()
    idx_df["hs300_ma60_slope"] = idx_df["hs300_ma60"] - idx_df["hs300_ma60"].shift(10)

    macro = idx_df.set_index("trade_date")

    if basic_dir.exists():
        b_glob = (basic_dir / "**" / "*.parquet").as_posix()
        bdf = con.execute(
            f"""
            SELECT trade_date,
                   median(CASE WHEN pb > 0 AND pb < 50 THEN pb END) AS med_pb
            FROM read_parquet('{b_glob}')
            GROUP BY 1 ORDER BY 1
            """
        ).df().set_index("trade_date")
        macro = macro.join(bdf, how="left")
    else:
        macro["med_pb"] = np.nan

    if sd_dir.exists():
        s_glob = (sd_dir / "**" / "*.parquet").as_posix()
        adf = con.execute(
            f"""
            SELECT trade_date, sum(amount) AS mkt_amt
            FROM read_parquet('{s_glob}')
            GROUP BY 1 ORDER BY 1
            """
        ).df().set_index("trade_date")
        macro = macro.join(adf, how="left")
    else:
        macro["mkt_amt"] = np.nan

    if mrg_dir.exists():
        m_glob = (mrg_dir / "**" / "*.parquet").as_posix()
        mdf = con.execute(
            f"""
            SELECT trade_date, sum(rzye) AS total_rzye
            FROM read_parquet('{m_glob}')
            GROUP BY 1 ORDER BY 1
            """
        ).df().set_index("trade_date")
        macro = macro.join(mdf, how="left")
        # 两融数据通常 T-1 晚间公布，最新一日允许向前填充 1 日
        macro["total_rzye"] = macro["total_rzye"].ffill(limit=2)
        macro["rzye_chg20_pct"] = (macro["total_rzye"] / macro["total_rzye"].shift(20) - 1.0) * 100.0
    else:
        macro["total_rzye"] = np.nan
        macro["rzye_chg20_pct"] = np.nan

    macro["amt_pct250"] = macro["mkt_amt"].rolling(250, min_periods=60).rank(pct=True)
    macro["pb_pct750"] = macro["med_pb"].rolling(750, min_periods=120).rank(pct=True)

    df = daily.join(macro, how="left").reset_index()
    if anchor_date:
        df = df[df["trade_date"] <= str(anchor_date)].copy()

    # 3. 分类标签与可执行策略提示
    mkt_codes, mkt_labels = [], []
    vol_labels, pb_labels, mrg_labels, style_labels = [], [], [], []
    panic_codes, panic_labels = [], []
    cap_grades, cap_tones = [], []
    meta_right_labels, meta_overheat_labels = [], []
    hint_tones, hints = [], []

    for _, r in df.iterrows():
        c = _safe_float(r.get("hs300_close"))
        m60 = _safe_float(r.get("hs300_ma60"))
        slp = _safe_float(r.get("hs300_ma60_slope"))
        if c is not None and m60 is not None and slp is not None:
            if c > m60 and slp > 0:
                mc, ml = "BULL", "牛市/多头趋势"
            elif c < m60 and slp < 0:
                mc, ml = "BEAR", "熊市/空头趋势"
            else:
                mc, ml = "RANGE", "震荡/过渡市"
        else:
            mc, ml = "RANGE", "震荡/过渡市"
        mkt_codes.append(mc)
        mkt_labels.append(ml)

        vp = _safe_float(r.get("amt_pct250"))
        if vp is None:
            vol_labels.append("量能未知")
        elif vp <= 0.25:
            vol_labels.append("地量缩量(≤25%)")
        elif vp >= 0.75:
            vol_labels.append("放量活跃(≥75%)")
        else:
            vol_labels.append("常态量能")

        pp = _safe_float(r.get("pb_pct750"))
        if pp is None:
            pb_labels.append("估值未知")
        elif pp <= 0.25:
            pb_labels.append("全A低估(≤25%)")
        elif pp >= 0.75:
            pb_labels.append("全A高估(≥75%)")
        else:
            pb_labels.append("中性估值")

        mg = _safe_float(r.get("rzye_chg20_pct"))
        if mg is None:
            mrg_labels.append("两融未知")
        elif mg < -2.0:
            mrg_labels.append("融资去杠杆")
        elif mg > 2.0:
            mrg_labels.append("融资加杠杆")
        else:
            mrg_labels.append("融资平稳")

        st = _safe_float(r.get("large_vs_all_20d"))
        if st is None:
            style_labels.append("风格均衡")
        elif st > 0.015:
            style_labels.append("大盘蓝筹占优")
        elif st < -0.015:
            style_labels.append("中小盘占优")
        else:
            style_labels.append("风格均衡")

        pr = _safe_float(r.get("panic_ratio")) or 0.0
        if pr >= 0.65:
            pc, pl = "SYSTEMIC_PANIC", "系统性恐慌(≥65%)"
        elif pr < 0.30:
            pc, pl = "LOW_PANIC", "低恐慌/多头(<30%)"
        else:
            pc, pl = "MID_CHOP", "常态震荡(30%~65%)"
        panic_codes.append(pc)
        panic_labels.append(pl)

        cg, ct = _capitulation_grade(pp, pr)
        cap_grades.append(cg)
        cap_tones.append(ct)

        rw = _safe_float(r.get("roll20_right_win5"))
        if rw is None:
            meta_right_labels.append("积累中")
        elif rw >= 0.60:
            meta_right_labels.append("右侧顺风期")
        elif rw < 0.40:
            meta_right_labels.append("右侧逆风期")
        else:
            meta_right_labels.append("右侧中性")

        ow = _safe_float(r.get("roll20_overheat_win5"))
        if ow is None:
            meta_overheat_labels.append("积累中")
        elif ow >= 0.60:
            meta_overheat_labels.append("⚠ 追高断头铡高危")
        elif ow < 0.40:
            meta_overheat_labels.append("追高风险已释")
        else:
            meta_overheat_labels.append("追高中性")

        # 暂附 code 供 _build_strategy_hint 使用
        r_tmp = r.copy()
        r_tmp["mkt_regime_code"] = mc
        ht, hs = _build_strategy_hint(r_tmp)
        hint_tones.append(ht)
        hints.append(hs)

    df["mkt_regime_code"] = mkt_codes
    df["mkt_regime_label"] = mkt_labels
    df["vol_regime_label"] = vol_labels
    df["pb_regime_label"] = pb_labels
    df["margin_regime_label"] = mrg_labels
    df["style_regime_label"] = style_labels
    df["panic_regime_code"] = panic_codes
    df["panic_regime_label"] = panic_labels
    df["capitulation_grade"] = cap_grades
    df["capitulation_tone"] = cap_tones
    df["meta_right_label"] = meta_right_labels
    df["meta_overheat_label"] = meta_overheat_labels
    df["strategy_tone"] = hint_tones
    df["strategy_hint"] = hints
    df["year"] = df["trade_date"].astype(str).str[:4]
    df["fetched_at"] = datetime.now().isoformat(timespec="seconds")

    if persist:
        replace_year_partition(
            df,
            "research",
            "p8_market_regime",
            pk=("trade_date",),
            source="p8_market_regime",
            drop_stale_years=True,
        )

    latest = df.iloc[-1]
    return {
        "status": "ok",
        "rows": int(len(df)),
        "latest_date": str(latest["trade_date"]),
        "mkt_regime": str(latest["mkt_regime_label"]),
        "vol_pct250": _safe_float(latest["amt_pct250"]),
        "pb_pct750": _safe_float(latest["pb_pct750"]),
        "rzye_chg20_pct": _safe_float(latest["rzye_chg20_pct"]),
        "panic_ratio": _safe_float(latest["panic_ratio"]),
        "overheat_ratio": _safe_float(latest["overheat_ratio"]),
    }
