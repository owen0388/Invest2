"""商品期货周期先导雷达（Phase 3：48 品种期货主连 × 三层验真映射周期股）。

数据流与零污染原则：
1. 原始期货主连日线存于 ``data/normalized/fut_daily_main``（按年分区）；
   - 首次或新加入品种自动回补 2020-01-01 至今；
   - 日常增量仅拉取 5 大交易所最近 3 个交易日（5 次 API 调用，~1.2 秒），只更新当年分区，绝不触碰历史年份。
2. 展示快照存于 ``data/research/``（Plan C 自动同步至线上只读服务器）：
   - ``p8_commodity_trend``：48 品种每日主连价格、MA20/MA60、5/10/20/60 日涨跌、2 年分位与期货级周期信号（~1.5 MB，支持 5 年任意日期历史回放与双轴对照图）；
   - ``p8_commodity_map``：经「财报主营纯度 × 申万三级行业 × 5 年股期相关度」三层验真的商品-A股映射表（~337 条连接）。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from ..core.config import PROJECT_ROOT
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition, upsert_year_partition

CONFIG_PATH = PROJECT_ROOT / "config" / "commodity_map.yaml"
EXCHANGES = ("SHFE", "DCE", "CZCE", "GFEX", "INE")

# 5 年实证（2021-09 ~ 2026-12，48 品种换月复权；双轨统计：20日去重独立事件 + 原始日频；T+1真实开盘价买入 - 买卖单边成本 0.106%/0.156%）
COMMODITY_SIGNAL_META: dict[str, dict[str, Any]] = {
    "DOUBLE_ICE": {
        "code": "DOUBLE_ICE",
        "label": "股期双冰点共振",
        "short_label": "股期双冰点",
        "tone": "good",
        "kind": "buy",
        "rule": "股票触发黄金/极限冰点 + 关联期货处于近 2 年低位（≤30%分位）",
        "stats": {
            "n": 2253,
            "dedup_n": 298,
            "raw_n": 2249,
            "w5": 55.4, "m5": 0.89, "c5": 16.1,
            "w20": 60.5, "m20": 2.60, "alpha20": 0.98,
            "w60": 70.3, "m60": 9.74, "alpha60": 6.02, "p75_60": 20.6,
            "w120": 51.1, "m120": 0.67,
            "bear_low_vol_60d": "79.5% (+12.4%)",
        },
        "horizon_text": "T+1开盘净收(独立298事件/原始2249次)：20日 60.5%(+2.6%) · 60日 70.3%(+9.7%/超额+6.0%) · 地量熊市60日 79.5%",
    },
    "EXTREME_BOTTOM_TURN": {
        "code": "EXTREME_BOTTOM_TURN",
        "label": "商品极寒底反转",
        "short_label": "极寒底反转",
        "tone": "good",
        "kind": "buy",
        "rule": "期货跌至近 2 年极寒区（≤10%分位）且近 5 日复权转阳（>+0.5%）+ 股票估值分位 ≥60",
        "stats": {
            "n": 13104,
            "dedup_n": 1924,
            "raw_n": 13066,
            "w5": 45.3, "m5": -0.35, "c5": 6.2,
            "w20": 52.3, "m20": 0.49, "alpha20": -0.52,
            "w60": 58.4, "m60": 2.80, "alpha60": -0.47, "p75_60": 14.8,
            "w120": 61.1, "m120": 5.12,
            "bear_low_vol_60d": "60日 +2.8%(左侧潜伏)",
        },
        "horizon_text": "T+1开盘净收(独立1924事件/原始13066次)：5日雷6.2% · 20日 52.3%(+0.5%) · 60日 58.4%(+2.8%)",
    },
    "LOW_WAVE1_BREAK": {
        "code": "LOW_WAVE1_BREAK",
        "label": "期货低位第1浪起爆",
        "short_label": "低位第1浪",
        "tone": "good",
        "kind": "buy",
        "rule": "期货近 2 年低位（≤30%分位）+ 复权站稳 MA20 向上 + 10 日涨 ≥3% + 股票低估(≥65)未过热",
        "stats": {
            "n": 6609,
            "dedup_n": 1126,
            "raw_n": 6599,
            "w5": 56.6, "m5": 0.57, "c5": 3.9,
            "w20": 57.3, "m20": 1.47, "alpha20": 0.38,
            "w60": 53.0, "m60": 1.09, "alpha60": 0.12, "p75_60": 10.0,
            "w120": 50.8, "m120": 0.33,
            "bear_low_vol_60d": "58.9% (超额+2.3%, 5d雷4.5%)",
        },
        "horizon_text": "T+1开盘净收(独立1126事件/原始6599次)：5日雷仅3.9% · 20日 57.3%(+1.5%) · 地量熊市60日 58.9%(超额+2.3%)",
    },
    "HIGH_TOP_ESCAPE": {
        "code": "HIGH_TOP_ESCAPE",
        "label": "周期高位逃顶警报",
        "short_label": "高位逃顶警报",
        "tone": "bad",
        "kind": "warn",
        "rule": "期货近 2 年高位（≥75%分位）复权跌破 MA20 且 10 日跌 ≥3% + 股票仍处高位（20日>5%或60日>15%）",
        "stats": {
            "n": 4729,
            "dedup_n": 1021,
            "raw_n": 5355,
            "w5": 38.1, "m5": -1.66, "c5": 23.5,
            "w20": 37.6, "m20": -4.01, "alpha20": -3.02,
            "w60": 37.4, "m60": -5.94, "alpha60": -3.88, "p75_60": 4.3,
            "w120": 32.6, "m120": -8.82,
            "bear_low_vol_60d": "跑输大盘 -9.1%",
        },
        "horizon_text": "T+1开盘净收(独立1021事件/原始5355次)：5日踩雷 23.5% · 20日 -4.0% · 60日 -5.9%(地量熊市跑输-9.1%)",
    },
}


def load_commodity_config(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_PATH
    if not p.exists():
        return {"version": 1, "groups": [], "commodities": []}
    with p.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {"version": 1, "groups": [], "commodities": []}


def _norm_trade_date(s: pd.Series) -> pd.Series:
    return s.astype(str).map(
        lambda d: f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d[:10]
    )


def _clean_fut_frame(df: pd.DataFrame, code_to_name: dict[str, str]) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    out = df.copy()
    if "fut_code" not in out.columns:
        out["fut_code"] = out["ts_code"].astype(str)
    out = out[out["fut_code"].isin(code_to_name)].copy()
    if out.empty:
        return pd.DataFrame()
    out["trade_date"] = _norm_trade_date(out["trade_date"])
    out["fut_name"] = out["fut_code"].map(code_to_name)
    for c in ("pre_close", "pre_settle", "open", "high", "low", "close", "settle", "vol", "oi", "amount"):
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
        else:
            out[c] = np.nan
    out["px"] = out["close"].where(out["close"].notna() & (out["close"] > 0), out["settle"])
    out = out.dropna(subset=["px", "trade_date"]).copy()
    out["year"] = out["trade_date"].str[:4].astype(int)
    cols = [
        "fut_code", "fut_name", "trade_date",
        "pre_close", "pre_settle", "open", "high", "low", "close", "settle", "px",
        "vol", "oi", "amount", "year",
    ]
    return out[cols].drop_duplicates(["fut_code", "trade_date"], keep="last")


def sync_commodity_futures(
    anchor_date: str | None = None,
    *,
    full_backfill: bool = False,
    recent_days: int = 3,
) -> dict[str, Any]:
    """同步 48 个核心商品期货主连日线到 ``data/normalized/fut_daily_main``。

    - 若某品种在本地缺失或 ``full_backfill=True``，则按品种一次拉满 2020-01-01 ~ anchor_date；
    - 否则走超快日更通道：按 5 大交易所 × 最近 ``recent_days`` 交易日拉取，仅写入当年分区，耗时 ~1.2 秒。
    """
    from ..providers.tushare_client import TushareClient

    cfg = load_commodity_config()
    commodities = cfg.get("commodities") or []
    if not commodities:
        return {"status": "empty_config", "rows": 0}

    code_to_name = {c["fut_code"]: c["name"] for c in commodities}
    end_ymd = (anchor_date or pd.Timestamp.today().strftime("%Y-%m-%d")).replace("-", "")

    existing = pd.DataFrame()
    try:
        existing = read_dataset("fut_daily_main", "normalized", date_col="trade_date")
    except Exception:  # noqa: BLE001
        existing = pd.DataFrame()

    existing_counts = (
        existing.groupby("fut_code").size().to_dict() if not existing.empty and "fut_code" in existing.columns else {}
    )
    missing_codes = [fc for fc in code_to_name if full_backfill or existing_counts.get(fc, 0) < 30]

    cli = TushareClient()
    new_frames: list[pd.DataFrame] = []
    mode = "incremental"

    if missing_codes:
        mode = "backfill" if len(missing_codes) == len(code_to_name) else "partial_backfill"
        for fcode in missing_codes:
            r = cli.call("fut_daily", {"ts_code": fcode, "start_date": "20200101", "end_date": end_ymd})
            if r.ok and r.rows:
                df_f = r.to_frame()
                df_f["fut_code"] = fcode
                cleaned = _clean_fut_frame(df_f, code_to_name)
                if not cleaned.empty:
                    new_frames.append(cleaned)
            time.sleep(0.04)

    # 增量拉取最近 recent_days 个交易日（5 大交易所，每天 5 次调用）
    if not full_backfill:
        cal = pd.DataFrame()
        try:
            cal = read_dataset("trade_cal", "normalized")
        except Exception:  # noqa: BLE001
            pass
        if not cal.empty and "cal_date" in cal.columns and "is_open" in cal.columns:
            c_dates = cal[cal["is_open"].astype(str) == "1"]["cal_date"].astype(str).map(
                lambda d: f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d[:10]
            )
            anchor_iso = f"{end_ymd[:4]}-{end_ymd[4:6]}-{end_ymd[6:8]}"
            target_days = sorted(c_dates[c_dates <= anchor_iso].unique())[-recent_days:]
        else:
            target_days = [f"{end_ymd[:4]}-{end_ymd[4:6]}-{end_ymd[6:8]}"]

        for d_iso in target_days:
            d_ymd = d_iso.replace("-", "")
            for exch in EXCHANGES:
                r = cli.call("fut_daily", {"exchange": exch, "trade_date": d_ymd})
                if r.ok and r.rows:
                    df_e = r.to_frame()
                    df_e["fut_code"] = df_e["ts_code"].astype(str)
                    cleaned = _clean_fut_frame(df_e, code_to_name)
                    if not cleaned.empty:
                        new_frames.append(cleaned)
                time.sleep(0.03)

    if not new_frames:
        return {"status": "no_new_rows", "mode": mode, "commodities": len(code_to_name)}

    inc = pd.concat(new_frames, ignore_index=True).drop_duplicates(["fut_code", "trade_date"], keep="last")
    touched_years = sorted(inc["year"].dropna().astype(int).unique().tolist())

    # 零污染写入：仅合并并原子覆盖受影响的年份分区
    upsert_year_partition(
        inc,
        "normalized",
        "fut_daily_main",
        pk=("fut_code", "trade_date"),
        year_col="year",
        source="tushare:fut_daily",
    )

    return {
        "status": "ok",
        "mode": mode,
        "new_rows": int(len(inc)),
        "touched_years": touched_years,
        "latest_date": str(inc["trade_date"].max()),
        "commodities": int(inc["fut_code"].nunique()),
    }


def _classify_futures_stage(df: pd.DataFrame) -> pd.DataFrame:
    """为每个商品每日标注期货级周期状态与信号（纯历史滚动，零未来函数）。"""
    out = df.copy()
    pct2y = out["pct_2y"].fillna(0.5)
    above_ma20 = out["above_ma20"].fillna(False)
    above_ma60 = out["above_ma60"].fillna(False)
    ma20_up = out["ma20_up"].fillna(False)
    ret5 = out["ret5"].fillna(0.0)
    ret10 = out["ret10"].fillna(0.0)

    # 均线形态
    out["ma_state"] = np.where(
        above_ma20 & above_ma60 & ma20_up,
        "多头趋势",
        np.where(
            above_ma20,
            "站上MA20",
            np.where(~above_ma20 & ~above_ma60, "空头弱势", "回踩跌破MA20"),
        ),
    )

    # 期货级先导信号（优先级：高位逃顶 > 低位第1浪 > 极寒底反转 > 极寒监控 > 高位警戒 > 常态）
    sig_code = np.full(len(out), "NEUTRAL", dtype=object)
    sig_label = np.full(len(out), "常态震荡", dtype=object)
    sig_tone = np.full(len(out), "muted", dtype=object)

    # 1. 高位警惕（2年>=80% 仍多头，提示关注是否跌破MA20）
    m_high_watch = (pct2y >= 0.80) & above_ma20
    sig_code[m_high_watch] = "HIGH_OVERHEAT_WATCH"
    sig_label[m_high_watch] = "2年高位警戒"
    sig_tone[m_high_watch] = "warn"

    # 2. 极寒蓄势（2年<=15% 仍在下跌，等待5日转阳）
    m_ice_watch = (pct2y <= 0.15) & (ret5 <= 0.005)
    sig_code[m_ice_watch] = "EXTREME_ICE_WATCH"
    sig_label[m_ice_watch] = "极寒底部观察"
    sig_tone[m_ice_watch] = "info"

    # 3. 商品极寒底反转（实证 60d 胜率 63.7% / +4.2%）
    m_ext_turn = (pct2y <= 0.10) & (ret5 > 0.005)
    sig_code[m_ext_turn] = "EXTREME_BOTTOM_TURN"
    sig_label[m_ext_turn] = "极寒底反转"
    sig_tone[m_ext_turn] = "good"

    # 4. 期货低位第1浪起爆（实证 5d 踩雷仅 2.9% / 20d 胜率 58.2%）
    m_wave1 = (pct2y <= 0.30) & above_ma20 & ma20_up & (ret10 >= 0.03)
    sig_code[m_wave1] = "LOW_WAVE1_BREAK"
    sig_label[m_wave1] = "低位第1浪起爆"
    sig_tone[m_wave1] = "good"

    # 5. 高位见顶破位警报（实证 60d 胜率仅 32.9% / -7.6%）
    m_top_warn = (pct2y >= 0.75) & (~above_ma20) & (ret10 <= -0.03)
    sig_code[m_top_warn] = "HIGH_TOP_ESCAPE"
    sig_label[m_top_warn] = "高位破位逃顶"
    sig_tone[m_top_warn] = "bad"

    out["fut_signal_code"] = sig_code
    out["fut_signal_label"] = sig_label
    out["fut_signal_tone"] = sig_tone
    return out


def build_commodity_snapshots(
    anchor_date: str | None = None,
    *,
    persist: bool = True,
    full_hist: bool = False,
) -> dict[str, Any]:
    """构建商品周期雷达研究快照（``p8_commodity_trend`` + ``p8_commodity_map``）。"""
    cfg = load_commodity_config()
    commodities = cfg.get("commodities") or []
    if not commodities:
        return {"status": "empty_config", "commodities": 0}

    fut = pd.DataFrame()
    try:
        fut = read_dataset("fut_daily_main", "normalized", date_col="trade_date")
    except Exception:  # noqa: BLE001
        fut = pd.DataFrame()

    if fut.empty:
        return {"status": "missing_fut_daily_main", "commodities": 0}

    fut["trade_date"] = fut["trade_date"].astype(str).str[:10]
    if anchor_date:
        fut = fut[fut["trade_date"] <= str(anchor_date)[:10]].copy()

    meta_by_code = {c["fut_code"]: c for c in commodities}
    fut = fut[fut["fut_code"].isin(meta_by_code)].copy()
    if fut.empty:
        return {"status": "empty_after_filter", "commodities": 0}

    fut = fut.sort_values(["fut_code", "trade_date"]).drop_duplicates(["fut_code", "trade_date"], keep="last").reset_index(drop=True)
    for c in ("pre_close", "pre_settle", "open", "high", "low", "close", "settle", "px", "vol", "oi"):
        if c in fut.columns:
            fut[c] = pd.to_numeric(fut[c], errors="coerce")
        else:
            fut[c] = np.nan

    # 期货主连换月复权（消除主力合约换月贴水/升水造成的假跳空，100% 因果零未来函数）：
    # 换月当日 Tushare pre_close 为新主力合约昨日收盘价，因此 close / pre_close - 1 为真实无跳空日涨幅。
    gf = fut.groupby("fut_code", observed=True)
    prev_px = gf["px"].shift(1)
    ref_prev = fut["pre_close"].where(fut["pre_close"].notna() & (fut["pre_close"] > 0), fut["pre_settle"])
    ref_prev = ref_prev.where(ref_prev.notna() & (ref_prev > 0), prev_px)
    fut["ret1"] = (fut["px"] / ref_prev - 1.0).where(prev_px.notna()).clip(-0.25, 0.25)
    fut["_adj_idx"] = (1.0 + fut["ret1"].fillna(0.0)).groupby(fut["fut_code"], observed=True).cumprod()

    gf = fut.groupby("fut_code", observed=True)
    adj_ma20 = gf["_adj_idx"].transform(lambda s: s.rolling(20, min_periods=10).mean())
    adj_ma60 = gf["_adj_idx"].transform(lambda s: s.rolling(60, min_periods=20).mean())
    fut["above_ma20"] = fut["_adj_idx"] > adj_ma20
    fut["above_ma60"] = fut["_adj_idx"] > adj_ma60
    fut["ma20_up"] = adj_ma20.groupby(fut["fut_code"], observed=True).diff(5) > 0
    fut["ma60_up"] = adj_ma60.groupby(fut["fut_code"], observed=True).diff(10) > 0
    # 展示用均线按当日真实合约价锚定，确保图上 px 与 ma20 的上下位置与复权均线判定完全一致
    fut["ma20"] = fut["px"] * (adj_ma20 / fut["_adj_idx"].replace(0, np.nan))
    fut["ma60"] = fut["px"] * (adj_ma60 / fut["_adj_idx"].replace(0, np.nan))
    fut["ret5"] = fut["_adj_idx"] / gf["_adj_idx"].shift(5) - 1.0
    fut["ret10"] = fut["_adj_idx"] / gf["_adj_idx"].shift(10) - 1.0
    fut["ret20"] = fut["_adj_idx"] / gf["_adj_idx"].shift(20) - 1.0
    fut["ret60"] = fut["_adj_idx"] / gf["_adj_idx"].shift(60) - 1.0
    # 1~2 年绝对价位分位保持使用真实价格 px（反映相对生产成本的物理价格区间，避免多年展期收益漂移）
    fut["pct_1y"] = gf["px"].transform(lambda s: s.rolling(250, min_periods=40).rank(pct=True))
    fut["pct_2y"] = gf["px"].transform(lambda s: s.rolling(500, min_periods=40).rank(pct=True))
    fut["dist_ma20"] = fut["_adj_idx"] / adj_ma20.replace(0, np.nan) - 1.0
    fut["dist_ma60"] = fut["_adj_idx"] / adj_ma60.replace(0, np.nan) - 1.0
    fut["fut_name"] = fut["fut_code"].map(lambda k: meta_by_code[k]["name"])
    fut["fut_group"] = fut["fut_code"].map(lambda k: meta_by_code[k]["group"])
    fut["unit"] = fut["fut_code"].map(lambda k: meta_by_code[k].get("unit", ""))

    fut = _classify_futures_stage(fut)
    # 仅保留 2021-01-01 至今的展示区间（前 1 年 2020 用于滚动分位预热，零冷启动偏差）
    trend = fut[fut["trade_date"] >= "2021-01-01"].copy()
    trend["year"] = trend["trade_date"].str[:4].astype(int)
    trend["fetched_at"] = now_utc_iso()

    keep_cols = [
        "trade_date", "fut_code", "fut_name", "fut_group", "unit",
        "open", "high", "low", "px", "vol", "oi",
        "ma20", "ma60", "above_ma20", "above_ma60", "ma20_up", "ma60_up",
        "ret1", "ret5", "ret10", "ret20", "ret60",
        "pct_1y", "pct_2y", "dist_ma20", "dist_ma60",
        "ma_state", "fut_signal_code", "fut_signal_label", "fut_signal_tone",
        "year", "fetched_at",
    ]
    trend = trend[keep_cols].reset_index(drop=True)

    # 构建映射表 p8_commodity_map
    map_rows = []
    ts_now = now_utc_iso()
    for idx, c in enumerate(commodities):
        for s_rank, s in enumerate(c.get("stocks") or []):
            map_rows.append({
                "fut_code": c["fut_code"],
                "fut_name": c["name"],
                "fut_group": c["group"],
                "unit": c.get("unit", ""),
                "impact_note": c.get("impact_note", ""),
                "commodity_order": idx,
                "stock_rank": s_rank + 1,
                "ts_code": s["ts_code"],
                "stock_name": s["name"],
                "sw_l3": s.get("sw_l3", ""),
                "mainbz_product": s.get("mainbz_product", ""),
                "mainbz_rev_pct": s.get("mainbz_rev_pct"),
                "corr_20d": s.get("corr_20d"),
                "fetched_at": ts_now,
            })
    map_df = pd.DataFrame(map_rows)

    trend_mode = "full"
    if persist:
        existing_years: set[int] = set()
        if not full_hist:
            base_dir = PROJECT_ROOT / "data" / "research" / "p8_commodity_trend"
            if base_dir.exists():
                for p in base_dir.glob("year=*"):
                    try:
                        existing_years.add(int(p.name.split("=", 1)[1]))
                    except ValueError:
                        pass
        cur_year = int(str(trend["trade_date"].max())[:4])
        if not full_hist and existing_years and cur_year in existing_years:
            trend_mode = "incremental_cur_year"
            replace_year_partition(
                trend[trend["year"] == cur_year].copy(),
                "research",
                "p8_commodity_trend",
                pk=("fut_code", "trade_date"),
                year_col="year",
                source="p8:commodity",
                drop_stale_years=False,
            )
        else:
            replace_year_partition(
                trend,
                "research",
                "p8_commodity_trend",
                pk=("fut_code", "trade_date"),
                year_col="year",
                source="p8:commodity",
                drop_stale_years=True,
            )

        # 映射表极小（~337 行），按 year=cur_year 单分区原子替换
        map_df["year"] = cur_year
        replace_year_partition(
            map_df,
            "research",
            "p8_commodity_map",
            pk=("fut_code", "ts_code"),
            year_col="year",
            source="p8:commodity_map",
            drop_stale_years=True,
        )

    latest_date = str(trend["trade_date"].max())
    lat = trend[trend["trade_date"] == latest_date]
    sig_counts = lat["fut_signal_code"].value_counts().to_dict()
    return {
        "status": "ok",
        "latest_date": latest_date,
        "commodities": int(lat["fut_code"].nunique()),
        "links": int(len(map_df)),
        "unique_stocks": int(map_df["ts_code"].nunique()) if not map_df.empty else 0,
        "trend_rows": int(len(trend)),
        "trend_mode": trend_mode,
        "signal_counts": sig_counts,
    }
