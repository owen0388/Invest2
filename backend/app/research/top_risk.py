"""顶部风险雷达（top_risk_v1.0）— 严格盘后 PIT 隔离快照构建器。

严格遵循 10 项上线前验收门禁（见 ``docs/TOP_RISK_RADAR_AUDIT_V1_0.md`` 与 ``config/top_risk_stats.json``）：
1. 盘后公告隔离：财报通过 ``merge_asof(..., allow_exact_matches=False)`` 强制 ``ann_date < trade_date``；
2. 4 个冻结因子：
   - F1 泡沫过热：``bias120 >= +35%`` 且 ``valuation_odds <= 25``（近3年滚动最贵 25% 区间）；
   - F2 高位放量滞涨：较60日低点涨 ≥25%、偏离MA60 ≥8%、5日均量/20日均量 ≥1.5x 且近5日涨幅 ≤+2%；
   - F3 高位相对行业走弱：近60日涨 ≥20% 或偏离MA120 ≥15%，且 20日跑输当时历史申万二级指数 ≥8%；
   - F4 高位+严格PIT财报转弱：偏离MA120 ≥15%，且已公告财报(``ann_date < trade_date``)中 ≥2 项恶化（未盈利研发期医药豁免利润与ROIC）；
3. 三级非强制清仓语义：
   - YELLOW（泡沫过热·关注）：F1；
   - ORANGE（高位背离·警惕）：F2 / F3 / F4 至少一项；
   - RED（顶部风险共振·高风险）：F1 与 (F2/F3/F4) 共振；周期股期货逃顶保持独立风险源不混算。
4. 轻量落盘：全 A 股仅落盘「所有触发 YELLOW/ORANGE/RED 的历史日 + 最新锚点日全量状态」（约 4~8 MB），
   零污染且可在只读线上服务器 2ms 内完成任意日期历史回看。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from ..core.config import PROJECT_ROOT
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, replace_year_partition

TOP_RISK_DATASET = "p8_top_risk_hist"
TOP_RISK_VERSION = "top_risk_v1.0"
TOP_RISK_STATS_PATH = PROJECT_ROOT / "config" / "top_risk_stats.json"

FROZEN_THRESHOLDS: dict[str, Any] = {
    "rule_version": TOP_RISK_VERSION,
    "f1_bias120_min": 0.35,
    "f1_val_odds_max": 25.0,
    "f2_from_lo60_min": 0.25,
    "f2_vol_ratio5_min": 1.50,
    "f2_ret5_max": 0.02,
    "f2_bias60_min": 0.08,
    "f3_ret60_min": 0.20,
    "f3_bias120_min": 0.15,
    "f3_rel_ind_20d_max": -0.08,
    "f4_bias120_min": 0.15,
    "f4_min_weak_dims": 2,
}

RISK_LEVEL_META: dict[str, dict[str, str]] = {
    "NONE": {
        "label": "常态（未触发顶部风险）",
        "short_label": "常态",
        "tone": "muted",
        "guidance": "当前未触发泡沫过热或高位背离风险，按既有买点与基本面节奏正常跟踪。",
    },
    "YELLOW": {
        "label": "黄色 · 泡沫过热（关注）",
        "short_label": "泡沫过热",
        "tone": "warn",
        "guidance": "估值与半年线偏离进入历史极端区：不追高、收紧趋势仓移动止盈，不因单一黄灯强制卖出核心仓。",
    },
    "ORANGE": {
        "label": "橙色 · 高位背离（警惕）",
        "short_label": "高位背离",
        "tone": "edge",
        "guidance": "高位出现量价滞涨、跑输所属行业或PIT财报转弱：建议评估趋势卫星仓，考虑分批降低风险敞口。",
    },
    "RED": {
        "label": "红色 · 顶部风险共振（高风险）",
        "short_label": "顶部风险共振",
        "tone": "risk",
        "guidance": "极端估值偏离与高位背离同时共振（未来60日深跌概率显著抬升）：优先评估趋势仓兑现，不自动清空核心仓，复核基本面与行业逻辑。",
    },
}


def load_top_risk_stats(path: Path | None = None) -> dict[str, Any]:
    p = path or TOP_RISK_STATS_PATH
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {}


def get_rule_hash() -> str:
    art = load_top_risk_stats()
    if art.get("rule_hash"):
        return str(art["rule_hash"])
    return hashlib.sha256(json.dumps(FROZEN_THRESHOLDS, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def build_top_risk_snapshot(
    anchor_date: str | None = None,
    *,
    persist: bool = True,
) -> dict[str, Any]:
    """构建全 A 股严格盘后 PIT 隔离顶部风险快照 ``data/research/p8_top_risk_hist``。"""
    sd_dir = layer_dir("normalized") / "stock_daily"
    bwd_dir = layer_dir("normalized") / "stock_daily_bwd"
    emp_dir = layer_dir("research") / "p8_empirical_stock_hist"
    fd_dir = layer_dir("research") / "p8_fundamental_delivery"
    sw_dir = layer_dir("normalized") / "sw_daily"

    if not sd_dir.exists() or not emp_dir.exists() or not fd_dir.exists():
        return {"status": "missing_upstream", "rows": 0}

    con = duckdb.connect()
    sd_glob = (sd_dir / "**" / "*.parquet").as_posix()
    bwd_glob = (bwd_dir / "**" / "*.parquet").as_posix()
    emp_glob = (emp_dir / "**" / "*.parquet").as_posix()
    fd_glob = (fd_dir / "**" / "*.parquet").as_posix()

    anchor_clause = f"AND CAST(d.trade_date AS VARCHAR) <= '{str(anchor_date)[:10]}'" if anchor_date else ""
    sd = con.execute(
        f"""
        SELECT d.ts_code, CAST(d.trade_date AS VARCHAR) AS trade_date,
               d.vol, b.close_bwd
        FROM read_parquet('{sd_glob}') d
        JOIN read_parquet('{bwd_glob}') b
          ON d.ts_code = b.ts_code AND CAST(d.trade_date AS VARCHAR) = CAST(b.trade_date AS VARCHAR)
        WHERE CAST(d.trade_date AS VARCHAR) >= '2020-06-01' {anchor_clause}
        """
    ).df()
    if sd.empty:
        return {"status": "empty_stock_daily", "rows": 0}

    sd["trade_date"] = sd["trade_date"].astype(str).str[:10]
    sd = sd.sort_values(["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last").reset_index(drop=True)
    sd["vol"] = pd.to_numeric(sd["vol"], errors="coerce")
    sd["close_bwd"] = pd.to_numeric(sd["close_bwd"], errors="coerce")

    gs = sd.groupby("ts_code", observed=True)
    ma60 = gs["close_bwd"].transform(lambda s: s.rolling(60, min_periods=60).mean())
    ma120 = gs["close_bwd"].transform(lambda s: s.rolling(120, min_periods=100).mean())
    lo60 = gs["close_bwd"].transform(lambda s: s.rolling(60, min_periods=20).min())
    vol5 = gs["vol"].transform(lambda s: s.rolling(5, min_periods=5).mean())
    vol20 = gs["vol"].transform(lambda s: s.rolling(20, min_periods=15).mean())

    sd["bias60"] = sd["close_bwd"] / ma60.replace(0, np.nan) - 1.0
    sd["bias120"] = sd["close_bwd"] / ma120.replace(0, np.nan) - 1.0
    sd["ret5"] = sd["close_bwd"] / gs["close_bwd"].shift(5) - 1.0
    sd["ret20"] = sd["close_bwd"] / gs["close_bwd"].shift(20) - 1.0
    sd["ret60"] = sd["close_bwd"] / gs["close_bwd"].shift(60) - 1.0
    sd["from_lo60"] = sd["close_bwd"] / lo60.replace(0, np.nan) - 1.0
    sd["vol_ratio5"] = vol5 / vol20.replace(0, np.nan)
    sd = sd[sd["trade_date"] >= "2021-01-01"].copy()
    latest_dt = str(sd["trade_date"].max())

    # 合并 valuation_odds (0~100 逆向估值赔率分)
    emp = con.execute(
        f"""
        SELECT ts_code, CAST(trade_date AS VARCHAR) AS trade_date, valuation_odds
        FROM read_parquet('{emp_glob}')
        WHERE CAST(trade_date AS VARCHAR) >= '2021-01-01'
        """
    ).df()
    emp["trade_date"] = emp["trade_date"].astype(str).str[:10]
    emp["valuation_odds"] = pd.to_numeric(emp["valuation_odds"], errors="coerce")
    emp = emp.drop_duplicates(["ts_code", "trade_date"], keep="last")
    df = sd.merge(emp, on=["ts_code", "trade_date"], how="left")

    # 严格盘后公告隔离合并财报（allow_exact_matches=False => ann_date < trade_date）
    fd = con.execute(
        f"""
        SELECT ts_code, CAST(ann_date AS VARCHAR) AS ann_date, CAST(end_date AS VARCHAR) AS end_date,
               l2_code, l2_name, company_archetype,
               rev_yoy_pct, q_dedt_yoy_state, q_dedt_yoy_pct, gm_yoy_pp, roic_yoy_pp
        FROM read_parquet('{fd_glob}')
        """
    ).df()
    fd["ann_date"] = fd["ann_date"].astype(str).str[:10]
    fd = fd.sort_values(["ts_code", "ann_date", "end_date"]).drop_duplicates(["ts_code", "ann_date"], keep="last")

    df["_td"] = pd.to_datetime(df["trade_date"])
    fd["_ad"] = pd.to_datetime(fd["ann_date"])
    df = pd.merge_asof(
        df.sort_values(["_td", "ts_code"]).reset_index(drop=True),
        fd.sort_values(["_ad", "ts_code"]).reset_index(drop=True),
        left_on="_td",
        right_on="_ad",
        by="ts_code",
        direction="backward",
        allow_exact_matches=False,
    )
    # 强断言：零盘后公告穿越
    assert int((df["ann_date"].notna() & (df["ann_date"] >= df["trade_date"])).sum()) == 0

    # 合并历史申万二级行业 20d 收益
    if sw_dir.exists() and list(sw_dir.rglob("*.parquet")):
        sw_glob = (sw_dir / "**" / "*.parquet").as_posix()
        swd = con.execute(
            f"""
            SELECT ts_code AS l2_code, CAST(trade_date AS VARCHAR) AS trade_date, close AS sw_close
            FROM read_parquet('{sw_glob}')
            WHERE CAST(trade_date AS VARCHAR) >= '2020-10-01'
            """
        ).df()
        swd["trade_date"] = swd["trade_date"].astype(str).str[:10]
        swd["sw_close"] = pd.to_numeric(swd["sw_close"], errors="coerce")
        swd = swd.sort_values(["l2_code", "trade_date"]).drop_duplicates(["l2_code", "trade_date"], keep="last")
        swd["sw_ret20"] = swd["sw_close"] / swd.groupby("l2_code", observed=True)["sw_close"].shift(20) - 1.0
        df = df.merge(swd[["l2_code", "trade_date", "sw_ret20"]], on=["l2_code", "trade_date"], how="left")
        df["rel_ind_20d"] = df["ret20"] - df["sw_ret20"]
    else:
        df["rel_ind_20d"] = np.nan

    # 精确计算 4 个冻结因子
    t = FROZEN_THRESHOLDS
    f1 = (df["bias120"] >= t["f1_bias120_min"]) & (df["valuation_odds"].fillna(50.0) <= t["f1_val_odds_max"])
    f2 = (
        (df["from_lo60"] >= t["f2_from_lo60_min"])
        & (df["vol_ratio5"] >= t["f2_vol_ratio5_min"])
        & (df["ret5"] <= t["f2_ret5_max"])
        & (df["bias60"] >= t["f2_bias60_min"])
    )
    f3 = ((df["ret60"] >= t["f3_ret60_min"]) | (df["bias120"] >= t["f3_bias120_min"])) & (
        df["rel_ind_20d"] <= t["f3_rel_ind_20d_max"]
    )

    is_bio = df["company_archetype"].fillna("") == "RD_BIOTECH"
    bad_rev = (df["rev_yoy_pct"] < 0).fillna(False).astype(int)
    bad_prof = (
        (~is_bio)
        & (df["q_dedt_yoy_state"].isin(["TURN_LOSS", "LOSS_WIDEN"]) | (df["q_dedt_yoy_pct"] < -15.0))
    ).fillna(False).astype(int)
    bad_gm = (df["gm_yoy_pp"] <= -2.0).fillna(False).astype(int)
    bad_roic = ((~is_bio) & (df["roic_yoy_pp"] <= -2.0)).fillna(False).astype(int)
    fin_bad_cnt = bad_rev + bad_prof + bad_gm + bad_roic
    f4 = (df["bias120"] >= t["f4_bias120_min"]) & (fin_bad_cnt >= t["f4_min_weak_dims"])

    orange_core = f2 | f3 | f4
    risk_level = np.where(
        f1 & orange_core,
        "RED",
        np.where(orange_core, "ORANGE", np.where(f1, "YELLOW", "NONE")),
    )

    df["f1_bubble"] = f1.astype(bool)
    df["f2_volume_stagnation"] = f2.astype(bool)
    df["f3_industry_weakness"] = f3.astype(bool)
    df["f4_pit_fundamental_weakness"] = f4.astype(bool)
    df["pit_fin_bad_cnt"] = fin_bad_cnt.astype(int)
    df["risk_level"] = risk_level

    # 轻量存储策略：保留全部触发行(YELLOW/ORANGE/RED) + 最新交易日全量股票行（支持全A查询与历史回看）
    keep_mask = (df["risk_level"] != "NONE") | (df["trade_date"] == latest_dt)
    out = df[keep_mask].copy()
    out["rule_version"] = TOP_RISK_VERSION
    out["rule_hash"] = get_rule_hash()
    out["data_quality"] = np.where(out["bias120"].notna() & out["valuation_odds"].notna(), "PASS", "PARTIAL")
    out["year"] = out["trade_date"].str[:4].astype(int)
    out["fetched_at"] = now_utc_iso()

    cols = [
        "trade_date", "ts_code", "rule_version", "rule_hash", "risk_level",
        "f1_bubble", "f2_volume_stagnation", "f3_industry_weakness", "f4_pit_fundamental_weakness",
        "bias120", "bias60", "valuation_odds", "vol_ratio5", "ret5", "ret60", "rel_ind_20d",
        "pit_fin_bad_cnt", "ann_date", "end_date", "l2_code", "l2_name",
        "data_quality", "year", "fetched_at",
    ]
    out = out[cols].drop_duplicates(["ts_code", "trade_date"], keep="last").reset_index(drop=True)

    if persist and not out.empty:
        replace_year_partition(
            out,
            "research",
            TOP_RISK_DATASET,
            pk=("ts_code", "trade_date"),
            year_col="year",
            source="p8:top_risk",
            drop_stale_years=True,
        )

    lat = out[out["trade_date"] == latest_dt]
    return {
        "status": "ok",
        "rule_version": TOP_RISK_VERSION,
        "rule_hash": get_rule_hash(),
        "latest_date": latest_dt,
        "rows": int(len(out)),
        "latest_stocks": int(len(lat)),
        "latest_dist": lat["risk_level"].value_counts().to_dict(),
    }
