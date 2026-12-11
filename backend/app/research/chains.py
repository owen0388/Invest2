"""产业链与细分环节每日定量监测引擎（YAML 驱动）。

从 ``config/industry_chains.yaml`` 读取全市场核心产业链及上/中/下游细分环节定义，
复用本地数据湖（``stock_daily_bwd`` / ``stock_daily`` / ``stock_daily_basic``），
每日自动计算每条产业链及每个细分环节的：

* 等权净值曲线（后复权口径，100 起步）、MA20 / MA60、5/20/60 日涨跌幅、60 日回撤；
* 内部上涨广度（``above_ma20_ratio`` 及 10 日变化、20 日峰值回落）；
* 拥挤度（成交额占全市场比例及 250 日滚动分位 ``q_amt_share``）；
* 估值安全垫（``pb_med`` / ``ep_med`` / ``dv_med`` 及 250 日滚动分位）；
* P8.5 同源 5+4 机会/风险状态判定与上下游传导差提示。

落盘三张轻量级只读展示表（总计 < 2 MB，云端零压力）：
* ``p8_chain_snapshot``：最新交易日全量产业链 + 细分环节快照；
* ``p8_chain_trend``：近 3 年（~750 交易日）产业链 + 细分环节净值与广度序列；
* ``p8_chain_stocks``：最新交易日各环节核心受益股明细（含环节角色备注与生效日期）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from ..core.config import PROJECT_ROOT
from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition
from ..p8.cockpit import THRESHOLDS, _expanding_pct, evaluate, humanize

logger = get_logger(__name__)

CONFIG_PATH = PROJECT_ROOT / "config" / "industry_chains.yaml"
SNAPSHOT_DATASET = "p8_chain_snapshot"
TREND_DATASET = "p8_chain_trend"
STOCKS_DATASET = "p8_chain_stocks"

STAGE_LABEL = {
    "upstream": "上游材料/设备",
    "midstream": "中游制造/模组",
    "downstream": "下游整机/应用",
    "chain": "整条产业链",
}

HISTORY_DAYS = 1250


def load_chains_config(path: Path | None = None) -> dict[str, Any]:
    """读取并校验产业链 YAML 配置。"""
    p = path or CONFIG_PATH
    if not p.exists():
        return {"version": "0", "updated_at": "", "chains": []}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {
        "version": str(data.get("version", "1.0")),
        "updated_at": str(data.get("updated_at", "")),
        "chains": list(data.get("chains") or []),
    }


def _all_codes(cfg: dict[str, Any]) -> list[str]:
    codes: set[str] = set()
    for ch in cfg.get("chains") or []:
        for nd in ch.get("nodes") or []:
            for st in nd.get("stocks") or []:
                c = str(st.get("code") or "").strip()
                if c:
                    codes.add(c)
    return sorted(codes)


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _compute_group_series(
    codes: list[str],
    px_piv: pd.DataFrame,
    ma20_piv: pd.DataFrame,
    amt_piv: pd.DataFrame,
    pb_piv: pd.DataFrame,
    ep_piv: pd.DataFrame,
    dv_piv: pd.DataFrame,
    mkt_amt: pd.Series,
) -> pd.DataFrame:
    """对一组股票计算等权净值、趋势、广度、估值与拥挤度逐日序列（严格 as-of）。"""
    valid = [c for c in codes if c in px_piv.columns]
    if not valid:
        return pd.DataFrame()

    sub_px = px_piv[valid]
    ret_mat = sub_px.pct_change(fill_method=None)
    # 单日极端异常值保护（停牌复牌或数据毛刺截断在 [-35%, +35%]）
    ret_mat = ret_mat.clip(-0.35, 0.35)
    daily_ret = ret_mat.mean(axis=1, skipna=True).fillna(0.0)
    has_any = sub_px.notna().any(axis=1)
    idx_close = (1.0 + daily_ret).cumprod() * 100.0
    idx_close = idx_close.where(has_any)

    ma20 = idx_close.rolling(20, min_periods=10).mean()
    ma60 = idx_close.rolling(60, min_periods=20).mean()
    ret5 = idx_close.pct_change(5, fill_method=None)
    ret20 = idx_close.pct_change(20, fill_method=None)
    ret60 = idx_close.pct_change(60, fill_method=None)
    peak60 = idx_close.rolling(60, min_periods=10).max()
    dd60 = idx_close / peak60 - 1.0

    # 内部广度：站上个股 MA20 占比
    sub_ma20 = ma20_piv[[c for c in valid if c in ma20_piv.columns]]
    aligned_px = sub_px[sub_ma20.columns]
    valid_ma = aligned_px.notna() & sub_ma20.notna()
    above_ma20 = ((aligned_px > sub_ma20) & valid_ma).sum(axis=1) / valid_ma.sum(axis=1).replace(0, np.nan)
    above_chg10 = above_ma20.diff(10)
    breadth_peak20 = above_ma20.rolling(20, min_periods=5).max()
    breadth_dd20 = breadth_peak20 - above_ma20

    # 拥挤度：组内总成交额 / 全市场总成交额
    sub_amt = amt_piv[[c for c in valid if c in amt_piv.columns]]
    amt_sum = sub_amt.sum(axis=1, min_count=1)
    amt_share = amt_sum / mkt_amt.reindex(amt_sum.index).replace(0, np.nan)

    # 估值中位数
    sub_pb = pb_piv[[c for c in valid if c in pb_piv.columns]]
    sub_ep = ep_piv[[c for c in valid if c in ep_piv.columns]]
    sub_dv = dv_piv[[c for c in valid if c in dv_piv.columns]]
    pb_med = sub_pb.median(axis=1, skipna=True)
    ep_med = sub_ep.median(axis=1, skipna=True)
    dv_med = sub_dv.median(axis=1, skipna=True)

    idx = idx_close.index
    df = pd.DataFrame({
        "trade_date": idx.astype(str),
        "close": idx_close.to_numpy(dtype=float),
        "ma20": ma20.reindex(idx).to_numpy(dtype=float),
        "ma60": ma60.reindex(idx).to_numpy(dtype=float),
        "ret5": ret5.reindex(idx).to_numpy(dtype=float),
        "ret20": ret20.reindex(idx).to_numpy(dtype=float),
        "ret60": ret60.reindex(idx).to_numpy(dtype=float),
        "drawdown60": dd60.reindex(idx).to_numpy(dtype=float),
        "above_ma20_ratio": above_ma20.reindex(idx).to_numpy(dtype=float),
        "above_ma20_chg10": above_chg10.reindex(idx).to_numpy(dtype=float),
        "breadth_dd20": breadth_dd20.reindex(idx).to_numpy(dtype=float),
        "amt_sum": amt_sum.reindex(idx).to_numpy(dtype=float),
        "amt_share": amt_share.reindex(idx).to_numpy(dtype=float),
        "pb_med": pb_med.reindex(idx).to_numpy(dtype=float),
        "ep_med": ep_med.reindex(idx).to_numpy(dtype=float),
        "dv_med": dv_med.reindex(idx).to_numpy(dtype=float),
    }).dropna(subset=["close"]).reset_index(drop=True)

    if df.empty:
        return df

    df["ma20_5ago"] = df["ma20"].shift(5)
    df["close_20max"] = df["close"].rolling(20, min_periods=5).max()
    df["ma60_dev"] = df["close"] / df["ma60"] - 1.0
    df["ret20_pct"] = _expanding_pct(df["ret20"])
    df["ma60_dev_pct"] = _expanding_pct(df["ma60_dev"])
    df["q_pb"] = _expanding_pct(df["pb_med"])
    df["q_ep"] = _expanding_pct(df["ep_med"])
    df["q_dv"] = _expanding_pct(df["dv_med"])
    df["q_amt_share"] = _expanding_pct(df["amt_share"])
    df["close_over_ma20"] = df["close"] > df["ma20"]
    df["ma20_rising"] = df["ma20"] > df["ma20_5ago"]
    df["near_20d_high"] = df["close"] >= df["close_20max"] * (1.0 - THRESHOLDS["near_high_gap"])
    return df


def build_chain_snapshots(
    day: str | None = None,
    *,
    persist: bool = True,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """构建产业链总览、细分环节快照、历史趋势与成分股表。"""
    cfg = load_chains_config(config_path)
    chains = cfg.get("chains") or []
    if not chains:
        return {"status": "empty_config", "chains": 0, "nodes": 0}

    codes = _all_codes(cfg)
    if not codes:
        return {"status": "no_codes", "chains": 0, "nodes": 0}

    # 取最近约 6 年行情（保证 1250 天/5年展示窗前还有 250 天暖机期）
    bwd = read_dataset("stock_daily_bwd", "normalized", start="2020-01-01", end=day, date_col="trade_date")
    if bwd.empty:
        bwd = read_dataset("stock_daily_bwd", "normalized", date_col="trade_date")
    if bwd.empty:
        return {"status": "no_stock_daily_bwd"}

    bwd["trade_date"] = bwd["trade_date"].astype(str)
    anchor = day or str(bwd["trade_date"].max())
    bwd = bwd[bwd["trade_date"] <= anchor]
    code_set = set(codes)

    bwd_sub = bwd[bwd["ts_code"].isin(code_set)][["trade_date", "ts_code", "close_bwd"]].copy()
    bwd_sub["close_bwd"] = _num(bwd_sub["close_bwd"])
    px_piv = (
        bwd_sub.drop_duplicates(["trade_date", "ts_code"], keep="last")
        .pivot(index="trade_date", columns="ts_code", values="close_bwd")
        .sort_index()
    )
    ma20_piv = px_piv.rolling(20, min_periods=10).mean()

    # 全市场成交额（用于计算拥挤度占全市场比重）+ 目标股成交额
    daily = read_dataset("stock_daily", "normalized", start="2022-01-01", end=anchor, date_col="trade_date")
    if daily.empty:
        daily = read_dataset("stock_daily", "normalized", date_col="trade_date")
    daily["trade_date"] = daily["trade_date"].astype(str)
    daily = daily[daily["trade_date"] <= anchor]
    daily["amount"] = _num(daily["amount"])
    daily["close"] = _num(daily["close"])
    mkt_amt = daily.groupby("trade_date", observed=True)["amount"].sum()

    d_sub = daily[daily["ts_code"].isin(code_set)][["trade_date", "ts_code", "close", "amount"]].copy()
    amt_piv = (
        d_sub.drop_duplicates(["trade_date", "ts_code"], keep="last")
        .pivot(index="trade_date", columns="ts_code", values="amount")
        .sort_index()
    )
    amt20_piv = amt_piv.rolling(20, min_periods=5).mean()

    # 估值数据（PB / EP / 股息率 / 流通市值）
    basic = read_dataset("stock_daily_basic", "normalized", start="2022-01-01", end=anchor, date_col="trade_date")
    if basic.empty:
        basic = read_dataset("stock_daily_basic", "normalized", date_col="trade_date")
    basic["trade_date"] = basic["trade_date"].astype(str)
    basic = basic[(basic["trade_date"] <= anchor) & (basic["ts_code"].isin(code_set))].copy()
    for c in ("pb", "pe_ttm", "dv_ttm", "circ_mv"):
        if c in basic.columns:
            basic[c] = _num(basic[c])
        else:
            basic[c] = np.nan
    basic["pb_pos"] = np.where(basic["pb"] > 0, basic["pb"], np.nan)
    basic["ep"] = np.where(basic["pe_ttm"] > 0, 1.0 / basic["pe_ttm"], np.nan)
    basic = basic.drop_duplicates(["trade_date", "ts_code"], keep="last")
    pb_piv = basic.pivot(index="trade_date", columns="ts_code", values="pb_pos").sort_index()
    ep_piv = basic.pivot(index="trade_date", columns="ts_code", values="ep").sort_index()
    dv_piv = basic.pivot(index="trade_date", columns="ts_code", values="dv_ttm").sort_index()

    # 最新日个股快照（供细分环节个股表展示）
    latest_px = d_sub[d_sub["trade_date"] == anchor].drop_duplicates("ts_code", keep="last").set_index("ts_code")
    latest_basic = basic[basic["trade_date"] == anchor].drop_duplicates("ts_code", keep="last").set_index("ts_code")
    stock_ret5 = px_piv.pct_change(5, fill_method=None).iloc[-1] if len(px_piv) > 5 else pd.Series(dtype=float)
    stock_ret20 = px_piv.pct_change(20, fill_method=None).iloc[-1] if len(px_piv) > 20 else pd.Series(dtype=float)
    stock_ret60 = px_piv.pct_change(60, fill_method=None).iloc[-1] if len(px_piv) > 60 else pd.Series(dtype=float)
    latest_amt20 = amt20_piv.iloc[-1] if not amt20_piv.empty else pd.Series(dtype=float)
    latest_above_ma20 = (px_piv.iloc[-1] > ma20_piv.iloc[-1]) if not px_piv.empty else pd.Series(dtype=bool)

    fetched_at = now_utc_iso()
    snap_rows: list[dict[str, Any]] = []
    trend_frames: list[pd.DataFrame] = []
    stock_rows: list[dict[str, Any]] = []

    for ch in chains:
        chain_id = str(ch["id"])
        chain_name = str(ch["name"])
        chain_style = str(ch.get("style", "growth"))
        chain_summary = str(ch.get("summary", ""))
        nodes = ch.get("nodes") or []

        # 1) 先算每个细分环节
        node_ret20_map: dict[str, float | None] = {}
        node_name_map: dict[str, str] = {}
        chain_codes: list[str] = []
        chain_node_snaps: list[dict[str, Any]] = []

        for nd in nodes:
            node_id = str(nd["id"])
            node_name = str(nd["name"])
            stage = str(nd.get("stage", "midstream"))
            logic = str(nd.get("logic", ""))
            upstream_ids = [str(x) for x in (nd.get("upstream_ids") or [])]
            nd_stocks = nd.get("stocks") or []
            nd_codes = [str(s["code"]) for s in nd_stocks if s.get("code")]
            chain_codes.extend(nd_codes)
            node_name_map[node_id] = node_name

            series = _compute_group_series(
                nd_codes, px_piv, ma20_piv, amt_piv, pb_piv, ep_piv, dv_piv, mkt_amt,
            )
            if series.empty:
                continue

            last = series.iloc[-1].to_dict()
            last["style"] = chain_style
            last["in_pool"] = False
            ev = evaluate(last)
            txt = humanize(last, ev)
            r20 = None if pd.isna(last["ret20"]) else float(last["ret20"])
            node_ret20_map[node_id] = r20

            rec = {
                "trade_date": str(last["trade_date"]),
                "chain_id": chain_id,
                "chain_name": chain_name,
                "node_id": node_id,
                "node_name": node_name,
                "is_chain": False,
                "stage": stage,
                "stage_label": STAGE_LABEL.get(stage, stage),
                "style": chain_style,
                "summary": chain_summary,
                "logic": logic,
                "upstream_ids": json.dumps(upstream_ids, ensure_ascii=False),
                "stock_count": len(nd_codes),
                "close": float(last["close"]),
                "ret5": None if pd.isna(last["ret5"]) else float(last["ret5"]),
                "ret20": r20,
                "ret60": None if pd.isna(last["ret60"]) else float(last["ret60"]),
                "drawdown60": None if pd.isna(last["drawdown60"]) else float(last["drawdown60"]),
                "above_ma20_ratio": None if pd.isna(last["above_ma20_ratio"]) else float(last["above_ma20_ratio"]),
                "amt_share": None if pd.isna(last["amt_share"]) else float(last["amt_share"]),
                "pb_med": None if pd.isna(last["pb_med"]) else float(last["pb_med"]),
                "ep_med": None if pd.isna(last["ep_med"]) else float(last["ep_med"]),
                "q_pb": None if pd.isna(last["q_pb"]) else float(last["q_pb"]),
                "q_ep": None if pd.isna(last["q_ep"]) else float(last["q_ep"]),
                "q_dv": None if pd.isna(last["q_dv"]) else float(last["q_dv"]),
                "q_amt_share": None if pd.isna(last["q_amt_share"]) else float(last["q_amt_share"]),
                "spread_vs_upstream": None,
                "transmission_note": "",
                **ev,
                **txt,
            }
            chain_node_snaps.append(rec)

            # 历史趋势（截取近 HISTORY_DAYS 天）
            sub_t = series.tail(HISTORY_DAYS)[[
                "trade_date", "close", "ma20", "ma60", "ret20", "above_ma20_ratio", "amt_share", "q_pb", "q_amt_share"
            ]].copy()
            sub_t["chain_id"] = chain_id
            sub_t["node_id"] = node_id
            trend_frames.append(sub_t)

            # 成分股明细
            for s in nd_stocks:
                code = str(s["code"])
                px_val = float(latest_px.at[code, "close"]) if code in latest_px.index else np.nan
                pb_val = float(latest_basic.at[code, "pb"]) if code in latest_basic.index else np.nan
                pe_val = float(latest_basic.at[code, "pe_ttm"]) if code in latest_basic.index else np.nan
                dv_val = float(latest_basic.at[code, "dv_ttm"]) if code in latest_basic.index else np.nan
                mv_val = float(latest_basic.at[code, "circ_mv"]) if code in latest_basic.index else np.nan
                stock_rows.append({
                    "trade_date": anchor,
                    "chain_id": chain_id,
                    "chain_name": chain_name,
                    "node_id": node_id,
                    "node_name": node_name,
                    "stage": stage,
                    "ts_code": code,
                    "name": str(s.get("name", code)),
                    "role_note": str(s.get("role_note", "")),
                    "added_date": str(s.get("added_date", "")),
                    "close": None if pd.isna(px_val) else px_val,
                    "ret5": None if pd.isna(stock_ret5.get(code, np.nan)) else float(stock_ret5.get(code)),
                    "ret20": None if pd.isna(stock_ret20.get(code, np.nan)) else float(stock_ret20.get(code)),
                    "ret60": None if pd.isna(stock_ret60.get(code, np.nan)) else float(stock_ret60.get(code)),
                    "pb": None if pd.isna(pb_val) else pb_val,
                    "pe_ttm": None if pd.isna(pe_val) else pe_val,
                    "dv_ttm": None if pd.isna(dv_val) else dv_val,
                    "circ_mv": None if pd.isna(mv_val) else mv_val,
                    "amt20": None if pd.isna(latest_amt20.get(code, np.nan)) else float(latest_amt20.get(code)),
                    "above_ma20": bool(latest_above_ma20.get(code, False)),
                })

        # 计算上下游 20 日涨幅传导差
        for rec in chain_node_snaps:
            ups = json.loads(rec["upstream_ids"])
            up_rets = [node_ret20_map[u] for u in ups if u in node_ret20_map and node_ret20_map[u] is not None]
            if up_rets and rec["ret20"] is not None:
                up_avg = float(np.mean(up_rets))
                spread = float(rec["ret20"]) - up_avg
                rec["spread_vs_upstream"] = round(spread, 5)
                up_names = "、".join(node_name_map.get(u, u) for u in ups)
                if spread <= -0.05:
                    rec["transmission_note"] = f"滞后上游（{up_names} 20日 {up_avg*100:+.1f}% vs 本环节 {rec['ret20']*100:+.1f}%，关注补涨传导）"
                elif spread >= 0.05:
                    rec["transmission_note"] = f"领跑上游（本环节 20日 {rec['ret20']*100:+.1f}% 强于 {up_names} {up_avg*100:+.1f}%）"
                else:
                    rec["transmission_note"] = f"与上游（{up_names}）基本同步"
            snap_rows.append(rec)

        # 2) 再算整条产业链汇总行（node_id = "__chain__"）
        uniq_chain_codes = sorted(set(chain_codes))
        ch_series = _compute_group_series(
            uniq_chain_codes, px_piv, ma20_piv, amt_piv, pb_piv, ep_piv, dv_piv, mkt_amt,
        )
        if not ch_series.empty:
            last = ch_series.iloc[-1].to_dict()
            last["style"] = chain_style
            last["in_pool"] = False
            ev = evaluate(last)
            txt = humanize(last, ev)
            snap_rows.append({
                "trade_date": str(last["trade_date"]),
                "chain_id": chain_id,
                "chain_name": chain_name,
                "node_id": "__chain__",
                "node_name": chain_name,
                "is_chain": True,
                "stage": "chain",
                "stage_label": STAGE_LABEL["chain"],
                "style": chain_style,
                "summary": chain_summary,
                "logic": chain_summary,
                "upstream_ids": "[]",
                "stock_count": len(uniq_chain_codes),
                "close": float(last["close"]),
                "ret5": None if pd.isna(last["ret5"]) else float(last["ret5"]),
                "ret20": None if pd.isna(last["ret20"]) else float(last["ret20"]),
                "ret60": None if pd.isna(last["ret60"]) else float(last["ret60"]),
                "drawdown60": None if pd.isna(last["drawdown60"]) else float(last["drawdown60"]),
                "above_ma20_ratio": None if pd.isna(last["above_ma20_ratio"]) else float(last["above_ma20_ratio"]),
                "amt_share": None if pd.isna(last["amt_share"]) else float(last["amt_share"]),
                "pb_med": None if pd.isna(last["pb_med"]) else float(last["pb_med"]),
                "ep_med": None if pd.isna(last["ep_med"]) else float(last["ep_med"]),
                "q_pb": None if pd.isna(last["q_pb"]) else float(last["q_pb"]),
                "q_ep": None if pd.isna(last["q_ep"]) else float(last["q_ep"]),
                "q_dv": None if pd.isna(last["q_dv"]) else float(last["q_dv"]),
                "q_amt_share": None if pd.isna(last["q_amt_share"]) else float(last["q_amt_share"]),
                "spread_vs_upstream": None,
                "transmission_note": "",
                **ev,
                **txt,
            })
            sub_t = ch_series.tail(HISTORY_DAYS)[[
                "trade_date", "close", "ma20", "ma60", "ret20", "above_ma20_ratio", "amt_share", "q_pb", "q_amt_share"
            ]].copy()
            sub_t["chain_id"] = chain_id
            sub_t["node_id"] = "__chain__"
            trend_frames.append(sub_t)

    snap_df = pd.DataFrame(snap_rows)
    trend_df = pd.concat(trend_frames, ignore_index=True) if trend_frames else pd.DataFrame()
    stocks_df = pd.DataFrame(stock_rows)

    if persist and not snap_df.empty:
        year = int(anchor[:4])
        snap_df["year"] = year
        snap_df["fetched_at"] = fetched_at
        replace_year_partition(
            snap_df, "research", SNAPSHOT_DATASET,
            pk=("trade_date", "chain_id", "node_id"), source="p10.chains",
            drop_stale_years=True,
        )
        if not trend_df.empty:
            trend_df["year"] = trend_df["trade_date"].str[:4].astype(int)
            trend_df["fetched_at"] = fetched_at
            for _y, chunk in trend_df.groupby("year"):
                replace_year_partition(
                    chunk, "research", TREND_DATASET,
                    pk=("trade_date", "chain_id", "node_id"), source="p10.chains",
                )
        if not stocks_df.empty:
            stocks_df["year"] = year
            stocks_df["fetched_at"] = fetched_at
            replace_year_partition(
                stocks_df, "research", STOCKS_DATASET,
                pk=("trade_date", "chain_id", "node_id", "ts_code"), source="p10.chains",
                drop_stale_years=True,
            )

    return {
        "status": "ok",
        "anchor_date": anchor,
        "chains": len(chains),
        "nodes": int((~snap_df["is_chain"]).sum()) if not snap_df.empty else 0,
        "stocks": int(len(stocks_df)),
        "trend_rows": int(len(trend_df)),
    }
