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

import json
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
SIGNAL_STATS_PATH = PROJECT_ROOT / "config" / "commodity_signal_stats.json"
COMMODITY_SIGNAL_VERSION = "v2.1"
EXCHANGES = ("SHFE", "DCE", "CZCE", "GFEX", "INE")

# 口径透明说明（前端与 API 直接透出，杜绝将可交割仓单误解为全社会总库存）
COMMODITY_INVENTORY_METHODOLOGY: dict[str, Any] = {
    "signal_version": COMMODITY_SIGNAL_VERSION,
    "indicator_name": "可交割库存与近端定价压力联合指标",
    "wsr_pct_1y_spec": (
        "交易所注册可交割仓单 250 交易日滚动分位（来自 Tushare fut_wsr 清洗后数据，已剔除广期所小计、"
        "大商所分库重复行及 INE 国际铜混入）；仅反映交易所交割体系内可交割库存，不等同于全行业厂库+社库总库存。"
        "若近 20 交易日内出现单日下降 ≥35%（交易所集中注销悬崖），20 日变化置空不误判为去库。"
    ),
    "basis_pct_spec": (
        "近远月定价结构 basis_pct = (近月连续合约 {SYM}L.{EX} 收盘价 / 主力连续合约 {SYM}.{EX} 收盘价) - 1。"
        "仅在近月≠主力、近月持仓量 OI≥1,000 手且 |basis|≤10% 时采信，前值最多延续 25 交易日并做 5 日滚动均值平滑；"
        "≥+0.3% 记为近月升水（Backwardation，近端定价偏紧），≤-0.3% 记为近月贴水（Contango/远月升水，近端定价偏弱）。"
    ),
    "industry_inventory_spec": (
        "全行业产业链库存（厂库 + 贸易商社库 + 下游原料/成品库存）当前未接入统一自动化日频数据源，"
        "系统显式标记为 UNKNOWN，不通过仓单或月差强行推断全行业库存水平。"
    ),
    "joint_states": {
        "TIGHT": "可交割偏紧（交易所仓单偏低/去化 + 近月升水，需结合现货成交验证）",
        "NEUTRAL": "中性/分歧（仓单与近端月差方向不一或均处中性区间）",
        "OVERSUPPLY": "交割压力·贴水警示（可交割仓单偏高/累积 + 近月贴水，谨慎看待期货反弹）",
    },
    "audit_script": "scripts/audit_commodity_inventory.py",
    "stats_artifact": "config/commodity_signal_stats.json",
}

# 信号规则基础定义；stats 与 horizon_text 优先从 scripts/audit_commodity_inventory.py 生成的
# config/commodity_signal_stats.json 动态加载，并与 COMMODITY_SIGNAL_VERSION 绑定。
_BASE_SIGNAL_META: dict[str, dict[str, Any]] = {
    "DOUBLE_ICE": {
        "code": "DOUBLE_ICE",
        "label": "股期双冰点共振",
        "short_label": "股期双冰点",
        "tone": "good",
        "kind": "buy",
        "rule": "股票触发黄金/极限冰点 + 关联期货处于近 2 年低位（≤30%分位）",
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "stats": {},
        "horizon_text": "请运行 scripts/audit_commodity_inventory.py 生成当期实证统计",
    },
    "EXTREME_BOTTOM_TURN": {
        "code": "EXTREME_BOTTOM_TURN",
        "label": "商品极寒底反转",
        "short_label": "极寒底反转",
        "tone": "good",
        "kind": "buy",
        "rule": "期货跌至近 2 年极寒区（≤10%分位）且近 5 日复权转阳（>+0.5%）+ 股票估值分位 ≥60",
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "stats": {},
        "horizon_text": "请运行 scripts/audit_commodity_inventory.py 生成当期实证统计",
    },
    "LOW_WAVE1_BREAK": {
        "code": "LOW_WAVE1_BREAK",
        "label": "期货低位第1浪起爆",
        "short_label": "低位第1浪",
        "tone": "good",
        "kind": "buy",
        "rule": "期货近 2 年低位（≤30%分位）+ 复权站稳 MA20 向上 + 10 日涨 ≥3% + 股票低估(≥65)未过热；结合可交割仓单与近远月结构防贴水压力反弹",
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "stats": {},
        "horizon_text": "请运行 scripts/audit_commodity_inventory.py 生成当期实证统计",
    },
    "HIGH_TOP_ESCAPE": {
        "code": "HIGH_TOP_ESCAPE",
        "label": "周期高位逃顶警报",
        "short_label": "高位逃顶警报",
        "tone": "bad",
        "kind": "warn",
        "rule": "期货近 2 年高位（≥75%分位）复权跌破 MA20 且 10 日跌 ≥3% + 股票仍处高位（20日>5%或60日>15%）",
        "signal_version": COMMODITY_SIGNAL_VERSION,
        "stats": {},
        "horizon_text": "请运行 scripts/audit_commodity_inventory.py 生成当期实证统计",
    },
}


def load_commodity_signal_stats(path: Path | None = None) -> dict[str, Any]:
    """读取由 ``scripts/audit_commodity_inventory.py`` 自动生成的版本化统计产物。"""
    p = path or SIGNAL_STATS_PATH
    if not p.exists():
        return {}
    try:
        with p.open("r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:  # noqa: BLE001
        return {}


def get_commodity_signal_meta(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """按当前策略版本动态拼装信号元数据与可复现统计（避免手写死常量漂移）。"""
    artifact = load_commodity_signal_stats(path)
    art_signals = artifact.get("signals") or {}
    art_ver = str(artifact.get("signal_version") or COMMODITY_SIGNAL_VERSION)
    art_range = artifact.get("date_range") or []
    out: dict[str, dict[str, Any]] = {}
    for code, base in _BASE_SIGNAL_META.items():
        item = dict(base)
        item["signal_version"] = art_ver
        item["stats_date_range"] = art_range
        art = art_signals.get(code)
        if isinstance(art, dict):
            item["stats"] = dict(art.get("stats") or {})
            item["stratified"] = dict(art.get("stratified") or {})
            if art.get("horizon_text"):
                item["horizon_text"] = str(art["horizon_text"])
        out[code] = item
    return out


COMMODITY_SIGNAL_META: dict[str, dict[str, Any]] = get_commodity_signal_meta()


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


def _clean_near_frame(df: pd.DataFrame, near_to_main: dict[str, str]) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    out = df.copy()
    raw_code = out["ts_code"].astype(str) if "ts_code" in out.columns else out["fut_code"].astype(str)
    out["fut_code"] = raw_code.map(near_to_main)
    out = out[out["fut_code"].notna()].copy()
    if out.empty:
        return pd.DataFrame()
    out["trade_date"] = _norm_trade_date(out["trade_date"])
    for c in ("close", "settle", "vol", "oi"):
        out[c] = pd.to_numeric(out[c], errors="coerce") if c in out.columns else np.nan
    out["near_px"] = out["close"].where(out["close"].notna() & (out["close"] > 0), out["settle"])
    out = out.dropna(subset=["near_px", "trade_date"]).copy()
    out["year"] = out["trade_date"].str[:4].astype(int)
    out = out.rename(columns={"vol": "near_vol", "oi": "near_oi"})
    cols = ["fut_code", "trade_date", "near_px", "near_vol", "near_oi", "year"]
    return out[cols].drop_duplicates(["fut_code", "trade_date"], keep="last")


def _clean_wsr_frame(df: pd.DataFrame, sym_to_code: dict[str, str]) -> pd.DataFrame:
    """清洗并按品种/交易日聚合交易所官方注册仓单日报（内置 3 项防重复计数红线）。"""
    if df.empty:
        return pd.DataFrame()
    d = df.copy()
    if "symbol" not in d.columns or "trade_date" not in d.columns:
        return pd.DataFrame()
    d["symbol_up"] = d["symbol"].astype(str).str.upper()
    d["fut_code"] = d["symbol_up"].map(sym_to_code)
    d = d[d["fut_code"].notna()].copy()
    if d.empty:
        return pd.DataFrame()
    # 红线1：剔除大商所（如生猪 LH）fut_name 为空的集团分库子行，防双倍统计
    if "fut_name" in d.columns:
        d = d[d["fut_name"].notna()].copy()
    if d.empty:
        return pd.DataFrame()
    fn = d["fut_name"].astype(str) if "fut_name" in d.columns else pd.Series("", index=d.index)
    wh = d["warehouse"].fillna("").astype(str) if "warehouse" in d.columns else pd.Series("", index=d.index)
    # 红线2：剔除广期所等交易所的「小计/合计/总计」汇总行
    d = d[(~fn.str.contains("小计|合计|总计", regex=True)) & (~wh.str.contains("小计|合计|总计", regex=True))].copy()
    # 红线3：剔除混入 CU 代码下的 INE 国际铜(BC)
    if "fut_name" in d.columns:
        d = d[~((d["symbol_up"] == "CU") & d["fut_name"].astype(str).str.contains("BC", case=False))].copy()
    if d.empty:
        return pd.DataFrame()
    d["trade_date"] = _norm_trade_date(d["trade_date"])
    d["vol"] = pd.to_numeric(d.get("vol"), errors="coerce").fillna(0.0)
    d["vol_chg"] = pd.to_numeric(d.get("vol_chg"), errors="coerce").fillna(0.0)
    d["unit"] = d["unit"].fillna("").astype(str) if "unit" in d.columns else ""
    d = d.drop_duplicates(
        subset=[c for c in ("trade_date", "fut_code", "fut_name", "warehouse", "vol", "vol_chg") if c in d.columns]
    )
    g = (
        d.groupby(["fut_code", "trade_date"], as_index=False)
        .agg(wsr_vol=("vol", "sum"), wsr_chg=("vol_chg", "sum"), wsr_unit=("unit", "first"))
    )
    g["year"] = g["trade_date"].str[:4].astype(int)
    return g[["fut_code", "trade_date", "wsr_vol", "wsr_chg", "wsr_unit", "year"]]


def sync_commodity_futures(
    anchor_date: str | None = None,
    *,
    full_backfill: bool = False,
    recent_days: int = 3,
) -> dict[str, Any]:
    """同步 48 个核心商品期货主连、近月连续及官方注册仓单到 Layer 2（``fut_daily_main`` / ``fut_daily_near`` / ``fut_wsr_daily``）。

    - 日常增量：5 大交易所 ``fut_daily`` 顺带同时提取主连 + 近月连续（0 额外调用），再加 3 次 ``fut_wsr`` 日更（总增量耗时 ~2.2 秒），仅更新当年分区，绝不触碰历史年份。
    """
    from ..providers.tushare_client import TushareClient

    cfg = load_commodity_config()
    commodities = cfg.get("commodities") or []
    if not commodities:
        return {"status": "empty_config", "rows": 0}

    code_to_name = {c["fut_code"]: c["name"] for c in commodities}
    near_to_main = {f"{fc.split('.')[0]}L.{fc.split('.')[1]}": fc for fc in code_to_name if "." in fc}
    sym_to_code = {fc.split(".")[0].upper(): fc for fc in code_to_name if "." in fc}
    end_ymd = (anchor_date or pd.Timestamp.today().strftime("%Y-%m-%d")).replace("-", "")

    existing = pd.DataFrame()
    try:
        existing = read_dataset("fut_daily_main", "normalized", date_col="trade_date")
    except Exception:  # noqa: BLE001
        existing = pd.DataFrame()

    existing_near = pd.DataFrame()
    try:
        existing_near = read_dataset("fut_daily_near", "normalized", date_col="trade_date")
    except Exception:  # noqa: BLE001
        existing_near = pd.DataFrame()

    existing_counts = (
        existing.groupby("fut_code").size().to_dict() if not existing.empty and "fut_code" in existing.columns else {}
    )
    near_counts = (
        existing_near.groupby("fut_code").size().to_dict()
        if not existing_near.empty and "fut_code" in existing_near.columns
        else {}
    )
    missing_codes = [fc for fc in code_to_name if full_backfill or existing_counts.get(fc, 0) < 30]
    missing_near = [fc for fc in code_to_name if full_backfill or near_counts.get(fc, 0) < 30]

    cli = TushareClient()
    new_frames: list[pd.DataFrame] = []
    near_frames: list[pd.DataFrame] = []
    wsr_frames: list[pd.DataFrame] = []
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

    if missing_near:
        for fcode in missing_near:
            sym, ex = fcode.split(".")
            ncode = f"{sym}L.{ex}"
            r = cli.call("fut_daily", {"ts_code": ncode, "start_date": "20200101", "end_date": end_ymd})
            if r.ok and r.rows:
                cleaned_n = _clean_near_frame(r.to_frame(), near_to_main)
                if not cleaned_n.empty:
                    near_frames.append(cleaned_n)
            time.sleep(0.04)

    # 增量拉取最近 recent_days 个交易日（5 大交易所同次提取主连 + 近月连续，外加 fut_wsr 仓单日报）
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
                    cleaned_n = _clean_near_frame(df_e, near_to_main)
                    if not cleaned_n.empty:
                        near_frames.append(cleaned_n)
                time.sleep(0.03)
            # 官方注册仓单日报（1 次调用拿到全市场 70+ 品种）
            r_w = cli.call("fut_wsr", {"trade_date": d_ymd})
            if r_w.ok and r_w.rows:
                cleaned_w = _clean_wsr_frame(r_w.to_frame(), sym_to_code)
                if not cleaned_w.empty:
                    wsr_frames.append(cleaned_w)
            time.sleep(0.03)

    near_rows_cnt = 0
    if near_frames:
        inc_near = pd.concat(near_frames, ignore_index=True).drop_duplicates(["fut_code", "trade_date"], keep="last")
        upsert_year_partition(
            inc_near,
            "normalized",
            "fut_daily_near",
            pk=("fut_code", "trade_date"),
            year_col="year",
            source="tushare:fut_daily_near",
        )
        near_rows_cnt = int(len(inc_near))

    wsr_rows_cnt = 0
    if wsr_frames:
        inc_wsr = pd.concat(wsr_frames, ignore_index=True).drop_duplicates(["fut_code", "trade_date"], keep="last")
        upsert_year_partition(
            inc_wsr,
            "normalized",
            "fut_wsr_daily",
            pk=("fut_code", "trade_date"),
            year_col="year",
            source="tushare:fut_wsr",
        )
        wsr_rows_cnt = int(len(inc_wsr))

    if not new_frames:
        return {
            "status": "no_new_rows",
            "mode": mode,
            "commodities": len(code_to_name),
            "near_rows": near_rows_cnt,
            "wsr_rows": wsr_rows_cnt,
        }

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
        "near_rows": near_rows_cnt,
        "wsr_rows": wsr_rows_cnt,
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

    # ---- 叠加官方仓单库存（fut_wsr_daily）与高流动近月期限结构（fut_daily_near），100% 因果零未来函数 ----
    near = pd.DataFrame()
    try:
        near = read_dataset("fut_daily_near", "normalized", date_col="trade_date")
    except Exception:  # noqa: BLE001
        near = pd.DataFrame()
    if not near.empty and "fut_code" in near.columns:
        near["trade_date"] = near["trade_date"].astype(str).str[:10]
        if anchor_date:
            near = near[near["trade_date"] <= str(anchor_date)[:10]].copy()
        for c in ("near_px", "near_oi"):
            near[c] = pd.to_numeric(near[c], errors="coerce") if c in near.columns else np.nan
        near = near[["fut_code", "trade_date", "near_px", "near_oi"]].drop_duplicates(["fut_code", "trade_date"], keep="last")
        fut = fut.merge(near, on=["fut_code", "trade_date"], how="left")
    else:
        fut["near_px"] = np.nan
        fut["near_oi"] = np.nan

    wsr = pd.DataFrame()
    try:
        wsr = read_dataset("fut_wsr_daily", "normalized", date_col="trade_date")
    except Exception:  # noqa: BLE001
        wsr = pd.DataFrame()
    if not wsr.empty and "fut_code" in wsr.columns:
        wsr["trade_date"] = wsr["trade_date"].astype(str).str[:10]
        if anchor_date:
            wsr = wsr[wsr["trade_date"] <= str(anchor_date)[:10]].copy()
        wsr["wsr_vol"] = pd.to_numeric(wsr["wsr_vol"], errors="coerce")
        wsr["wsr_unit"] = wsr["wsr_unit"].fillna("").astype(str) if "wsr_unit" in wsr.columns else ""
        wsr = wsr.sort_values(["fut_code", "trade_date"]).drop_duplicates(["fut_code", "trade_date"], keep="last")
        gw = wsr.groupby("fut_code", observed=True)
        wsr["wsr_pct_1y"] = gw["wsr_vol"].transform(lambda s: s.rolling(250, min_periods=40).rank(pct=True))
        wsr_med250 = gw["wsr_vol"].transform(lambda s: s.rolling(250, min_periods=40).median())
        wsr_prev20 = gw["wsr_vol"].shift(20)
        denom20 = np.maximum(wsr_prev20.fillna(0.0), wsr_med250.fillna(0.0) * 0.25)
        wsr_chg20_raw = np.where(denom20 > 0, (wsr["wsr_vol"] - wsr_prev20) / denom20, np.nan)
        # 集中注销悬崖防护（单日暴降 ≥35% 如广期所11月底集中注销）：20日内不误判为真去库
        daily_drop = (wsr["wsr_vol"] - gw["wsr_vol"].shift(1)) / gw["wsr_vol"].shift(1).replace(0, np.nan)
        wsr["_is_cliff"] = daily_drop <= -0.35
        wsr["wsr_cliff_20d"] = gw["_is_cliff"].transform(lambda s: s.rolling(20, min_periods=1).max()).fillna(0) > 0
        wsr["wsr_chg20"] = np.where(wsr["wsr_cliff_20d"], np.nan, wsr_chg20_raw)
        wsr["wsr_active"] = gw["wsr_vol"].transform(lambda s: s.rolling(250, min_periods=20).max()).fillna(0) > 0
        fut = fut.merge(
            wsr[["fut_code", "trade_date", "wsr_vol", "wsr_unit", "wsr_pct_1y", "wsr_chg20", "wsr_cliff_20d", "wsr_active"]],
            on=["fut_code", "trade_date"],
            how="left",
        )
    else:
        fut["wsr_vol"] = np.nan
        fut["wsr_unit"] = ""
        fut["wsr_pct_1y"] = np.nan
        fut["wsr_chg20"] = np.nan
        fut["wsr_cliff_20d"] = False
        fut["wsr_active"] = False

    fut["wsr_cliff_20d"] = fut["wsr_cliff_20d"].fillna(False).astype(bool)
    fut["wsr_active"] = fut["wsr_active"].fillna(False).astype(bool)
    fut["wsr_unit"] = fut["wsr_unit"].fillna("").astype(str)
    # 若该品种近 250 日始终无仓单，将分位与变化置空以免误导
    fut.loc[~fut["wsr_active"], ["wsr_pct_1y", "wsr_chg20"]] = np.nan

    # 高流动近月期限结构（排除同月合约、要求近月持仓 ≥1000 手、剔除交割月 |basis|>10% 异常值，5日平滑）
    same_contract = (
        fut["near_px"].notna()
        & (np.abs(fut["near_px"] - fut["px"]) < 1e-6)
        & (fut["near_oi"].fillna(-1) == fut["oi"].fillna(-2))
    )
    basis_raw = np.where(fut["near_px"].notna() & (fut["px"] > 0), fut["near_px"] / fut["px"] - 1.0, np.nan)
    basis_liq_raw = np.where(
        (~same_contract) & (fut["near_oi"].fillna(0) >= 1000) & (np.abs(basis_raw) <= 0.10),
        basis_raw,
        np.nan,
    )
    fut["_basis_liq_raw"] = basis_liq_raw
    fut["basis_pct"] = (
        fut.groupby("fut_code", observed=True)["_basis_liq_raw"]
        .transform(lambda s: s.ffill(limit=25).rolling(5, min_periods=1).mean())
    )

    # 三独立状态字段（杜绝把交易所仓单直接等同于全社会库存）
    tight_wsr = (fut["wsr_pct_1y"] <= 0.35) | (fut["wsr_chg20"] <= -0.05)
    loose_wsr = (fut["wsr_pct_1y"] >= 0.65) | (fut["wsr_chg20"] >= 0.05)
    has_wsr = fut["wsr_active"] & fut["wsr_pct_1y"].notna()

    # 1) 交易所可交割仓单状态
    fut["deliverable_inventory_state"] = np.where(
        ~has_wsr,
        "NO_RECEIPT_DATA",
        np.where(tight_wsr, "LOW_OR_DRAW", np.where(loose_wsr, "HIGH_OR_BUILD", "MODERATE")),
    )
    fut["deliverable_inventory_label"] = np.where(
        ~has_wsr,
        "无交易所注册仓单",
        np.where(tight_wsr, "可交割仓单偏低/去化", np.where(loose_wsr, "可交割仓单偏高/累积", "可交割仓单适中")),
    )

    # 2) 近远月定价结构状态（basis_pct = near/main - 1，高流动近月 OI>=1000 且 |basis|<=10%）
    has_basis = fut["basis_pct"].notna()
    is_near_prem = fut["basis_pct"] >= 0.003
    is_near_disc = fut["basis_pct"] <= -0.003
    fut["near_term_pricing_state"] = np.where(
        ~has_basis,
        "ILLIQUID_OR_SAME",
        np.where(is_near_prem, "NEAR_PREMIUM", np.where(is_near_disc, "NEAR_DISCOUNT", "FLAT")),
    )
    fut["near_term_pricing_label"] = np.where(
        ~has_basis,
        "同月或低流动未定",
        np.where(is_near_prem, "近月升水(近端偏紧)", np.where(is_near_disc, "近月贴水(远月升水/近端偏弱)", "近远月平水")),
    )

    # 3) 全行业厂库/社库总库存状态（未接入可靠日频源前显式标 UNKNOWN，绝不强行推断）
    fut["industry_inventory_state"] = "UNKNOWN"
    fut["industry_inventory_label"] = "未接入(未知)"

    # 联合指标（可交割库存与近端定价压力联合判断，绑定 COMMODITY_SIGNAL_VERSION）
    is_tight = tight_wsr & is_near_prem
    is_oversupply = loose_wsr & is_near_disc

    fut["phys_code"] = np.where(is_tight, "TIGHT", np.where(is_oversupply, "OVERSUPPLY", "NEUTRAL"))
    fut["phys_label"] = np.where(is_tight, "可交割偏紧", np.where(is_oversupply, "交割压力·贴水警示", "中性/分歧"))
    fut["phys_tone"] = np.where(is_tight, "good", np.where(is_oversupply, "warn", "muted"))
    fut["signal_version"] = COMMODITY_SIGNAL_VERSION

    def _fmt_phys_summary(row: pd.Series) -> str:
        parts: list[str] = []
        wp = row["wsr_pct_1y"]
        wc = row["wsr_chg20"]
        cliff = bool(row["wsr_cliff_20d"])
        bp = row["basis_pct"]
        if pd.notna(wp):
            s_w = f"可交割仓单1年{float(wp)*100:.0f}%分位"
            if cliff:
                s_w += "(含集中注销)"
            elif pd.notna(wc):
                if float(wc) <= -0.05:
                    s_w += f"/20日去化{float(wc)*100:+.0f}%"
                elif float(wc) >= 0.05:
                    s_w += f"/20日累积{float(wc)*100:+.0f}%"
            parts.append(s_w)
        if pd.notna(bp):
            bval = float(bp) * 100
            if bval >= 0.3:
                parts.append(f"近月升水+{bval:.1f}%(近端偏紧)")
            elif bval <= -0.3:
                parts.append(f"近月贴水{bval:.1f}%(远月升水)")
            else:
                parts.append(f"近远月平水{bval:+.1f}%")
        return " · ".join(parts) if parts else "暂无可交割仓单/高流动月差数据"

    fut["phys_summary"] = fut.apply(_fmt_phys_summary, axis=1)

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
        "wsr_vol", "wsr_unit", "wsr_pct_1y", "wsr_chg20", "wsr_cliff_20d",
        "basis_pct",
        "deliverable_inventory_state", "deliverable_inventory_label",
        "near_term_pricing_state", "near_term_pricing_label",
        "industry_inventory_state", "industry_inventory_label",
        "phys_code", "phys_label", "phys_tone", "phys_summary",
        "signal_version",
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
