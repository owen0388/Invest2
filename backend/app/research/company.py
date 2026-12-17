"""公司深度研究引擎（Phase 2）。

为产业链知识图谱中的核心上市公司（~200 只）构建三张轻量级只读快照：
* ``p8_company_profile``：产业链位置、主营业务营收占比（``fina_mainbz``）、
  近 8 期 PIT 财务表现、自身 3 年估值分位、角色/排雷标签、结构化反方证据清单；
* ``p8_company_trend``：近 500 交易日动态前复权价格（``close_fwd``）、MA20/MA60 与成交额；
* ``p8_company_ann``：近 60 日巨潮资讯核心公告（已分类打标 + 官方原文 PDF 链接）。
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset, replace_year_partition, upsert_year_partition
from ..providers.cninfo import fetch_batch_announcements
from ..providers.tushare_client import TushareClient
from .chains import load_chains_config

logger = get_logger(__name__)

MAINBZ_DATASET = "fin_mainbz"
PROFILE_DATASET = "p8_company_profile"
TREND_DATASET = "p8_company_trend"
ANN_DATASET = "p8_company_ann"

TREND_DAYS = 1260


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _chain_positions_map(cfg: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    pos: dict[str, list[dict[str, str]]] = {}
    for ch in cfg.get("chains") or []:
        cid, cname = str(ch["id"]), str(ch["name"])
        for nd in ch.get("nodes") or []:
            nid, nname, stage = str(nd["id"]), str(nd["name"]), str(nd.get("stage", "midstream"))
            for st in nd.get("stocks") or []:
                code = str(st.get("code") or "").strip()
                if not code:
                    continue
                pos.setdefault(code, []).append({
                    "chain_id": cid,
                    "chain_name": cname,
                    "node_id": nid,
                    "node_name": nname,
                    "stage": stage,
                    "role_note": str(st.get("role_note", "")),
                    "added_date": str(st.get("added_date", "")),
                })
    return pos


def sync_chain_mainbz(
    codes: list[str],
    *,
    max_age_days: int = 30,
) -> pd.DataFrame:
    """增量同步核心股主营业务构成（``fina_mainbz``，按产品 ``type=P``）。

    已缓存且在 ``max_age_days`` 天内拉取过的股票直接跳过，避免日常重复耗费 Tushare 配额。
    """
    existing = pd.DataFrame()
    try:
        existing = read_dataset(MAINBZ_DATASET, "normalized", date_col="end_date")
    except Exception:  # noqa: BLE001
        existing = pd.DataFrame()

    fresh_cutoff = (date.today() - timedelta(days=max_age_days)).isoformat()
    fresh_codes: set[str] = set()
    if not existing.empty and "fetched_at" in existing.columns:
        recent = existing[existing["fetched_at"].astype(str).str[:10] >= fresh_cutoff]
        fresh_codes = set(recent["ts_code"].astype(str).unique())

    todo = [c for c in codes if c not in fresh_codes]
    if todo:
        client = TushareClient()
        fetched_at = now_utc_iso()
        frames: list[pd.DataFrame] = []
        for code in todo:
            resp = client.call("fina_mainbz", {"ts_code": code, "type": "P"})
            if resp.ok and resp.rows:
                f = resp.to_frame()
                f["ts_code"] = code
                f["end_date"] = f["end_date"].astype(str).map(
                    lambda d: f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 and "-" not in d else d
                )
                f["fetched_at"] = fetched_at
                f["source"] = "tushare.fina_mainbz"
                frames.append(f)
            time.sleep(0.05)
        if frames:
            new_df = pd.concat(frames, ignore_index=True)
            new_df["year"] = pd.to_datetime(new_df["end_date"], errors="coerce").dt.year.fillna(2026).astype(int)
            for _y, chunk in new_df.groupby("year"):
                upsert_year_partition(
                    chunk, "normalized", MAINBZ_DATASET,
                    pk=("ts_code", "end_date", "bz_item"), source="tushare.fina_mainbz",
                )
            existing = read_dataset(MAINBZ_DATASET, "normalized", date_col="end_date")

    return existing


_MAINBZ_SUMMARY_EXACT = frozenset({
    "产品", "行业", "地区", "合计", "小计", "合计特别调整", "主营业务",
    "总计", "内部抵销", "分部间抵销", "抵销", "其他业务合计", "主营业务收入",
})
_MAINBZ_SUMMARY_PREFIXES = (
    "合计", "小计", "分产品", "分行业", "分地区", "抵销", "内部抵销", "分部间抵销",
)


def _is_mainbz_summary(item: str) -> bool:
    s = str(item or "").strip()
    if not s or s in _MAINBZ_SUMMARY_EXACT:
        return True
    return s.startswith(_MAINBZ_SUMMARY_PREFIXES)


def _build_mainbz_lookup(mbz: pd.DataFrame) -> dict[str, tuple[str, list[dict[str, Any]]]]:
    """按最新报告期提取每家公司真实主营构成：优先按产品(P)，缺失时回退行业(I)/地区(D)，并剔除维度汇总行。"""
    if mbz.empty or "bz_sales" not in mbz.columns:
        return {}
    df = mbz.copy()
    df["bz_sales"] = _num(df["bz_sales"])
    df = df.dropna(subset=["bz_sales"])
    df = df[df["bz_sales"] > 0]
    if df.empty:
        return {}
    df["bz_item_clean"] = df["bz_item"].fillna("").astype(str).str.strip()
    has_code = "bz_code" in df.columns
    if has_code:
        df["bz_code_clean"] = df["bz_code"].fillna("").astype(str).str.strip().str.upper()

    out: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for code, grp in df.groupby("ts_code", observed=True):
        last_end = str(grp["end_date"].max())
        sub_all = grp[grp["end_date"].astype(str) == last_end]

        chosen = pd.DataFrame()
        summary_total = 0.0
        if has_code:
            for dim, header_name in (("P", "产品"), ("I", "行业"), ("D", "地区")):
                dim_rows = sub_all[sub_all["bz_code_clean"] == dim]
                if dim_rows.empty:
                    continue
                detail = dim_rows[~dim_rows["bz_item_clean"].map(_is_mainbz_summary)]
                if not detail.empty:
                    chosen = detail
                    hdr = dim_rows[dim_rows["bz_item_clean"] == header_name]
                    if not hdr.empty:
                        summary_total = float(hdr["bz_sales"].max())
                    break
        if chosen.empty:
            chosen = sub_all[~sub_all["bz_item_clean"].map(_is_mainbz_summary)]
        if chosen.empty:
            continue

        chosen = (
            chosen.sort_values("bz_sales", ascending=False)
            .drop_duplicates(subset=["bz_item_clean"], keep="first")
        )
        detail_sum = float(chosen["bz_sales"].sum())
        total = max(summary_total, detail_sum) if summary_total > 0 else detail_sum
        if total <= 0:
            continue
        items = []
        for _, r in chosen.head(6).iterrows():
            sales = float(r["bz_sales"])
            items.append({
                "item": str(r["bz_item_clean"] or "其他"),
                "sales": round(sales, 2),
                "share_pct": round(sales / total * 100.0, 1),
            })
        out[str(code)] = (last_end, items)
    return out


def _prev_quarter_end(ed: str) -> str:
    if len(ed) < 10:
        return ""
    y, md = int(ed[:4]), ed[5:10]
    if md == "03-31":
        return f"{y - 1}-12-31"
    if md == "06-30":
        return f"{y}-03-31"
    if md == "09-30":
        return f"{y}-06-30"
    if md == "12-31":
        return f"{y}-09-30"
    return ""


def _prev_year_end(ed: str) -> str:
    return f"{int(ed[:4]) - 1}-{ed[5:10]}" if len(ed) >= 10 else ""


def _build_fin_lookup(codes: set[str], anchor: str) -> dict[str, list[dict[str, Any]]]:
    """提取每只股票近 8 个报告期的 PIT 财务核心指标（含同年相减反算的真实单季扣非净利润、真单季环比与同比斜率）。"""
    ind = read_dataset("fin_indicator", "normalized", date_col="end_date")
    if ind.empty:
        return {}
    ind = ind[ind["ts_code"].isin(codes)].copy()
    ind["ann_date"] = ind["ann_date"].astype(str)
    ind["end_date"] = ind["end_date"].astype(str)
    ind = ind[ind["ann_date"] <= anchor]
    ind = ind.sort_values(["ts_code", "end_date", "ann_date"]).drop_duplicates(["ts_code", "end_date"], keep="last")
    for c in ("or_yoy", "dt_netprofit_yoy", "netprofit_yoy", "roe_yearly", "debt_to_assets", "profit_dedt", "grossprofit_margin"):
        if c in ind.columns:
            ind[c] = _num(ind[c])
        else:
            ind[c] = np.nan

    cf = read_dataset("fin_cashflow", "normalized", date_col="end_date")
    cf_map: dict[tuple[str, str], float] = {}
    if not cf.empty and "n_cashflow_act" in cf.columns:
        cf = cf[cf["ts_code"].isin(codes)].copy()
        cf["ann"] = cf["f_ann_date"].where(cf["f_ann_date"].notna(), cf["ann_date"]).astype(str)
        cf = cf[cf["ann"] <= anchor].sort_values(["ts_code", "end_date", "ann"]).drop_duplicates(
            ["ts_code", "end_date"], keep="last"
        )
        cf["n_cashflow_act"] = _num(cf["n_cashflow_act"])
        for c, ed, v in zip(cf["ts_code"], cf["end_date"].astype(str), cf["n_cashflow_act"]):
            if pd.notna(v):
                cf_map[(str(c), ed)] = float(v)

    min_base = 1e7  # 1000 万元基数下限，过滤微利基数失真
    out: dict[str, list[dict[str, Any]]] = {}
    for code, grp in ind.groupby("ts_code", observed=True):
        grp_s = grp.sort_values("end_date")
        # 1) 同年度相减反算 100% 真实单季扣非净利润（profit_dedt 为年内累计口径）
        cum_dedt = {
            str(ed): float(v)
            for ed, v in zip(grp_s["end_date"], grp_s["profit_dedt"])
            if pd.notna(v)
        }
        gm_map = {
            str(ed): float(v)
            for ed, v in zip(grp_s["end_date"], grp_s["grossprofit_margin"])
            if pd.notna(v)
        }
        q_dedt_map: dict[str, float] = {}
        for ed, cv in cum_dedt.items():
            if ed[5:10] == "03-31":
                q_dedt_map[ed] = cv
            elif ed[5:10] in ("06-30", "09-30", "12-31"):
                pv = cum_dedt.get(_prev_quarter_end(ed))
                if pv is not None:
                    q_dedt_map[ed] = cv - pv

        q_yoy_map: dict[str, float] = {}
        for ed, qv in q_dedt_map.items():
            yv = q_dedt_map.get(_prev_year_end(ed))
            if yv is not None and abs(yv) >= min_base:
                q_yoy_map[ed] = (qv - yv) / abs(yv) * 100.0

        sub = grp_s.tail(8)
        rows = []
        for _, r in sub.iloc[::-1].iterrows():
            ed = str(r["end_date"])
            np_yoy = r["dt_netprofit_yoy"] if pd.notna(r["dt_netprofit_yoy"]) else r["netprofit_yoy"]
            qv = q_dedt_map.get(ed)
            pq = q_dedt_map.get(_prev_quarter_end(ed))
            q_qoq = (
                round((qv - pq) / abs(pq) * 100.0, 1)
                if (qv is not None and pq is not None and abs(pq) >= min_base)
                else None
            )
            qy = q_yoy_map.get(ed)
            pqy = q_yoy_map.get(_prev_quarter_end(ed))
            q_slope = round(qy - pqy, 1) if (qy is not None and pqy is not None) else None
            q_turn = bool(qy is not None and pqy is not None and pqy < 0 and qy > 0 and qv is not None and qv > min_base)
            gmv = gm_map.get(ed)
            pgmv = gm_map.get(_prev_quarter_end(ed))
            gm_qoq = round(gmv - pgmv, 2) if (gmv is not None and pgmv is not None) else None

            rows.append({
                "end_date": ed,
                "ann_date": str(r.get("ann_date") or ""),
                "rev_yoy": None if pd.isna(r["or_yoy"]) else round(float(r["or_yoy"]), 1),
                "np_yoy": None if pd.isna(np_yoy) else round(float(np_yoy), 1),
                "q_dedt": None if qv is None else round(qv, 2),
                "q_dedt_qoq": q_qoq,
                "q_dedt_yoy": None if qy is None else round(qy, 1),
                "q_dedt_slope": q_slope,
                "q_dedt_yoy_turn": q_turn,
                "gm": None if gmv is None else round(gmv, 1),
                "gm_qoq": gm_qoq,
                "roe": None if pd.isna(r["roe_yearly"]) else round(float(r["roe_yearly"]), 1),
                "debt_ratio": None if pd.isna(r["debt_to_assets"]) else round(float(r["debt_to_assets"]), 1),
                "ocf": cf_map.get((str(code), ed)),
            })
        out[str(code)] = rows
    return out


def build_counter_evidence(
    *,
    pb_pct_3y: float | None,
    pe_ttm: float | None,
    ret20: float | None,
    role_tags: str,
    risk_tags: str,
    fin_rows: list[dict[str, Any]],
    risk_anns: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """纯客观、可复核的反方证据清单（绝不做主观评级，只列事实触发项）。"""
    items: list[dict[str, str]] = []
    if risk_tags:
        items.append({"level": "high", "title": "财务排雷触发", "detail": f"P1 PIT 排雷标签：{risk_tags}"})
    if "leader" in (role_tags or "").split(","):
        items.append({
            "level": "high",
            "title": "领涨龙头追涨反转风险",
            "detail": "当前处于板块 20 日涨幅前 20%（领涨龙头）；P7 实证该角色在 A 股个股层面 1 个月动量显著反转。",
        })
    if ret20 is not None and ret20 >= 0.25:
        items.append({
            "level": "medium",
            "title": "短期急涨乖离较大",
            "detail": f"近 20 个交易日已上涨 {ret20 * 100:+.1f}%，短期获利盘丰厚，追高赔率显著下降。",
        })
    if pb_pct_3y is not None and pb_pct_3y >= 0.85:
        items.append({
            "level": "medium",
            "title": "估值处于自身近 3 年高位",
            "detail": f"当前 PB 位于自身近 3 年 {pb_pct_3y * 100:.0f}% 分位，安全边际偏薄，对业绩兑现要求苛刻。",
        })
    if pe_ttm is not None and pe_ttm < 0:
        items.append({"level": "high", "title": "TTM 净利润为负", "detail": f"当前 PE(TTM) = {pe_ttm:.1f}，处于亏损状态。"})
    elif pe_ttm is not None and pe_ttm > 80:
        items.append({"level": "medium", "title": "高市盈率透支预期", "detail": f"当前 PE(TTM) = {pe_ttm:.1f} 倍，隐含极高成长假设。"})
    if fin_rows:
        latest = fin_rows[0]
        if latest.get("rev_yoy") is not None and latest["rev_yoy"] < 0:
            items.append({
                "level": "medium",
                "title": "最新期营收同比下滑",
                "detail": f"{latest['end_date']} 营收同比 {latest['rev_yoy']:+.1f}%，基本面尚未验证高景气。",
            })
        if latest.get("np_yoy") is not None and latest["np_yoy"] < -20:
            qoq = latest.get("q_dedt_qoq")
            slope = latest.get("q_dedt_slope")
            if (qoq is not None and float(qoq) >= 30) or (slope is not None and float(slope) >= 20):
                extra = []
                if qoq is not None:
                    extra.append(f"真单季扣非环比 {float(qoq):+.1f}%")
                if slope is not None:
                    extra.append(f"单季扣非同比斜率 {float(slope):+.1f}pp")
                items.append({
                    "level": "medium",
                    "title": "累计扣非同比仍负·但真单季环比/斜率改善",
                    "detail": f"{latest['end_date']} 累计扣非同比 {latest['np_yoy']:+.1f}%（{'，'.join(extra)}，需结合估值辨别是否底部拐点）。",
                })
            else:
                items.append({
                    "level": "high",
                    "title": "最新期扣非净利大幅下滑",
                    "detail": f"{latest['end_date']} 扣非净利同比 {latest['np_yoy']:+.1f}%，警惕业绩证伪。",
                })
        if latest.get("debt_ratio") is not None and latest["debt_ratio"] > 65:
            items.append({
                "level": "medium",
                "title": "资产负债率偏高",
                "detail": f"{latest['end_date']} 资产负债率 {latest['debt_ratio']:.1f}%（>65%）。",
            })
        if latest.get("ocf") is not None and latest["ocf"] < 0:
            items.append({
                "level": "medium",
                "title": "经营现金流净额为负",
                "detail": f"{latest['end_date']} 经营活动现金流净额为负，盈利含金量需核查。",
            })
    for a in risk_anns[:3]:
        items.append({
            "level": "high",
            "title": f"近期{a['category']}公告",
            "detail": f"{a['ann_date']}：{a['title']}",
        })
    return items


def _has_prior_year_trend(anchor_year: int) -> bool:
    prev_dir = layer_dir("research") / TREND_DATASET / f"year={anchor_year - 1}"
    return prev_dir.exists() and any(prev_dir.glob("*.parquet"))


def build_company_snapshots(
    day: str | None = None,
    *,
    persist: bool = True,
    fetch_mainbz: bool = True,
    fetch_ann: bool = True,
    full_hist: bool = False,
) -> dict[str, Any]:
    """构建产业链核心公司的深度研究快照、前复权走势与巨潮公告表。

    日常更新（``full_hist=False``）且上一年走势分区已落盘时，仅加载近 2 年日线计算均线与当年走势，
    并仅覆写当年分区（1-2 月同时覆写上年年末分区），历史年份（2021~上年）原封不动，避免污染与冗余上传。
    """
    cfg = load_chains_config()
    pos_map = _chain_positions_map(cfg)
    chain_codes = sorted(pos_map.keys())
    chain_set = set(chain_codes)

    # P8 个股榜中的角色与排雷标签（同时合并全市场标的，确保从板块/驾驶舱进入任意个股都有完整研究数据）
    role_map: dict[str, tuple[str, str]] = {}
    rank_codes: set[str] = set()
    try:
        sr = read_dataset("p8_stock_rank", "research", date_col="trade_date")
        if not sr.empty:
            sr_latest = sr[sr["trade_date"].astype(str) == str(sr["trade_date"].max())]
            rank_codes = set(sr_latest["ts_code"].astype(str).unique())
            for c, grp in sr_latest.groupby("ts_code", observed=True):
                rtags = sorted({t for s in grp["role_tags"].dropna() for t in str(s).split(",") if t})
                xtags = sorted({t for s in grp["risk_tags"].dropna() for t in str(s).split("、") if t})
                role_map[str(c)] = (",".join(rtags), "、".join(xtags))
    except Exception:  # noqa: BLE001
        pass

    codes = sorted(chain_set | rank_codes)
    if not codes:
        return {"status": "no_codes", "companies": 0}
    code_set = set(codes)

    probe_year = int((day or date.today().isoformat())[:4])
    incremental_trend = (not full_hist) and _has_prior_year_trend(probe_year)
    px_start = f"{probe_year - 1}-01-01" if incremental_trend else "2021-01-01"

    bwd = read_dataset("stock_daily_bwd", "normalized", start=px_start, end=day, date_col="trade_date")
    if bwd.empty:
        return {"status": "no_stock_daily_bwd"}
    bwd["trade_date"] = bwd["trade_date"].astype(str)
    anchor = day or str(bwd["trade_date"].max())
    anchor_year = int(anchor[:4])
    if incremental_trend and not _has_prior_year_trend(anchor_year):
        incremental_trend = False
        bwd = read_dataset("stock_daily_bwd", "normalized", start="2021-01-01", end=anchor, date_col="trade_date")
        bwd["trade_date"] = bwd["trade_date"].astype(str)
        px_start = "2021-01-01"

    bwd = bwd[(bwd["trade_date"] <= anchor) & (bwd["ts_code"].isin(code_set))][
        ["trade_date", "ts_code", "close_bwd"]
    ].copy()
    bwd["close_bwd"] = _num(bwd["close_bwd"])

    daily = read_dataset("stock_daily", "normalized", start=px_start, end=anchor, date_col="trade_date")
    daily["trade_date"] = daily["trade_date"].astype(str)
    daily = daily[(daily["trade_date"] <= anchor) & (daily["ts_code"].isin(code_set))][
        ["trade_date", "ts_code", "close", "amount"]
    ].copy()
    daily["close"] = _num(daily["close"])
    daily["amount"] = _num(daily["amount"])

    basic = read_dataset("stock_daily_basic", "normalized", start="2021-01-01", end=anchor, date_col="trade_date")
    basic["trade_date"] = basic["trade_date"].astype(str)
    bcols = [c for c in ["trade_date", "ts_code", "pb", "pe_ttm", "dv_ttm", "circ_mv"] if c in basic.columns]
    basic = basic[(basic["trade_date"] <= anchor) & (basic["ts_code"].isin(code_set))][bcols].copy()
    for c in ("pb", "pe_ttm", "dv_ttm", "circ_mv"):
        basic[c] = _num(basic[c]) if c in basic.columns else np.nan

    sb = read_dataset("stock_basic", "normalized")
    sb_map = sb.drop_duplicates("ts_code").set_index("ts_code").to_dict("index") if not sb.empty else {}

    # 主营业务构成（仅对产业链核心股增量拉 Tushare，其余复用本地 fin_mainbz 缓存）
    mbz_df = sync_chain_mainbz(chain_codes) if (fetch_mainbz and chain_codes) else pd.DataFrame()
    if mbz_df.empty:
        try:
            mbz_df = read_dataset(MAINBZ_DATASET, "normalized", date_col="end_date")
        except Exception:  # noqa: BLE001
            mbz_df = pd.DataFrame()
    mbz_lookup = _build_mainbz_lookup(mbz_df)

    # 巨潮近 60 日核心公告（仅对产业链核心股拉取；fetch_ann=False 时复用本地已落盘公告）
    if fetch_ann and chain_codes:
        ann_df = fetch_batch_announcements(chain_codes, days=60, sleep_s=0.04)
    else:
        try:
            ann_df = read_dataset(ANN_DATASET, "research", date_col="ann_date")
        except Exception:  # noqa: BLE001
            ann_df = pd.DataFrame()
    ann_by_code: dict[str, list[dict[str, Any]]] = {}
    if not ann_df.empty:
        for c, grp in ann_df.groupby("ts_code", observed=True):
            ann_by_code[str(c)] = grp.to_dict("records")

    # PIT 财务近 8 期（覆盖全市场）
    fin_lookup = _build_fin_lookup(code_set, anchor)

    # 近 20 日资金流汇总（mf5 / mf20 / elg5，用于黄金冰点 Pro、高股息买阴、大盘倒车与优选右侧 Pro 实盘判定）
    mf_lookup: dict[str, tuple[float | None, float | None, float | None]] = {}
    try:
        mf_start = (date.fromisoformat(anchor[:10]) - timedelta(days=50)).isoformat()
        mf_df = read_dataset("moneyflow", "normalized", start=mf_start, end=anchor, date_col="trade_date")
        if not mf_df.empty and "ts_code" in mf_df.columns:
            mf_df = mf_df[mf_df["ts_code"].isin(code_set)].copy()
            mf_df["trade_date"] = mf_df["trade_date"].astype(str)
            mf_df = mf_df[mf_df["trade_date"] <= anchor].sort_values(["ts_code", "trade_date"]).drop_duplicates(
                ["ts_code", "trade_date"], keep="last"
            )
            mf_df["net_mf"] = _num(mf_df["net_mf_amount"]) if "net_mf_amount" in mf_df.columns else np.nan
            if "buy_elg_amount" in mf_df.columns and "sell_elg_amount" in mf_df.columns:
                mf_df["elg_net"] = _num(mf_df["buy_elg_amount"]) - _num(mf_df["sell_elg_amount"])
            else:
                mf_df["elg_net"] = np.nan
            for c, g_mf in mf_df.groupby("ts_code", observed=True):
                t5 = g_mf.tail(5)
                t20 = g_mf.tail(20)
                m5 = None if t5["net_mf"].isna().all() else round(float(t5["net_mf"].sum()), 2)
                m20 = None if t20["net_mf"].isna().all() else round(float(t20["net_mf"].sum()), 2)
                e5 = None if t5["elg_net"].isna().all() else round(float(t5["elg_net"].sum()), 2)
                mf_lookup[str(c)] = (m5, m20, e5)
    except Exception:  # noqa: BLE001
        pass

    fetched_at = now_utc_iso()
    profile_rows: list[dict[str, Any]] = []
    trend_frames: list[pd.DataFrame] = []

    merged = bwd.merge(daily, on=["trade_date", "ts_code"], how="left").sort_values(["ts_code", "trade_date"])
    merged = merged.drop_duplicates(["ts_code", "trade_date"], keep="last")
    basic = basic.sort_values(["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last")
    basic_groups = {str(k): v for k, v in basic.groupby("ts_code", observed=True)}

    for code_raw, g in merged.groupby("ts_code", observed=True):
        code = str(code_raw)
        if g.empty:
            continue
        valid_real = g.dropna(subset=["close", "close_bwd"])
        if valid_real.empty or float(valid_real["close_bwd"].iloc[-1]) <= 0:
            continue
        scale = float(valid_real["close"].iloc[-1]) / float(valid_real["close_bwd"].iloc[-1])
        close_fwd = g["close_bwd"] * scale
        ma20 = close_fwd.rolling(20, min_periods=10).mean()
        ma60 = close_fwd.rolling(60, min_periods=20).mean()
        amt20 = g["amount"].rolling(20, min_periods=5).mean()

        keep_days = TREND_DAYS
        sub_t = pd.DataFrame({
            "trade_date": g["trade_date"].iloc[-keep_days:].values,
            "ts_code": code,
            "close_fwd": close_fwd.iloc[-keep_days:].astype("float32").values,
            "ma20": ma20.iloc[-keep_days:].astype("float32").values,
            "ma60": ma60.iloc[-keep_days:].astype("float32").values,
            "amount": g["amount"].iloc[-keep_days:].astype("float32").values,
        })
        trend_frames.append(sub_t)

        last_px = float(close_fwd.iloc[-1])
        cb = g["close_bwd"].values
        r5 = float(cb[-1] / cb[-6] - 1.0) if len(cb) >= 6 and cb[-6] > 0 else None
        r20 = float(cb[-1] / cb[-21] - 1.0) if len(cb) >= 21 and cb[-21] > 0 else None
        r60 = float(cb[-1] / cb[-61] - 1.0) if len(cb) >= 61 and cb[-61] > 0 else None
        peak60 = float(np.nanmax(cb[-60:])) if len(cb) > 0 else 0.0
        dd60 = float(cb[-1] / peak60 - 1.0) if peak60 > 0 else None
        ma20_v = ma20.iloc[-1]
        above_ma20 = bool(pd.notna(ma20_v) and last_px > float(ma20_v))
        amt20_v = None if pd.isna(amt20.iloc[-1]) else float(amt20.iloc[-1])

        bg = basic_groups.get(code)
        pb_val = pe_val = dv_val = mv_val = pb_pct_3y = pe_pct_3y = None
        if bg is not None and not bg.empty:
            lb = bg.iloc[-1]
            pb_val = None if pd.isna(lb["pb"]) else float(lb["pb"])
            pe_val = None if pd.isna(lb["pe_ttm"]) else float(lb["pe_ttm"])
            dv_val = None if pd.isna(lb["dv_ttm"]) else float(lb["dv_ttm"])
            mv_val = None if pd.isna(lb["circ_mv"]) else float(lb["circ_mv"])
            pb_hist = bg["pb"].dropna()
            pb_hist = pb_hist[pb_hist > 0]
            if pb_val is not None and pb_val > 0 and len(pb_hist) >= 20:
                pb_pct_3y = round(float((pb_hist <= pb_val).mean()), 4)
            pe_hist = bg["pe_ttm"].dropna()
            pe_hist = pe_hist[pe_hist > 0]
            if pe_val is not None and pe_val > 0 and len(pe_hist) >= 20:
                pe_pct_3y = round(float((pe_hist <= pe_val).mean()), 4)

        sb_row = sb_map.get(code, {})
        rtags, xtags = role_map.get(code, ("", ""))
        mbz_date, mbz_items = mbz_lookup.get(code, ("", []))
        fin_rows = fin_lookup.get(code, [])
        anns = ann_by_code.get(code, [])
        risk_anns = [a for a in anns if a.get("is_risk")]
        cpos = pos_map.get(code, [])

        counter = build_counter_evidence(
            pb_pct_3y=pb_pct_3y,
            pe_ttm=pe_val,
            ret20=r20,
            role_tags=rtags,
            risk_tags=xtags,
            fin_rows=fin_rows,
            risk_anns=risk_anns,
        )

        latest_ann = str(fin_rows[0].get("ann_date") or "") if fin_rows else ""
        rev_accel = None
        if len(fin_rows) >= 2 and fin_rows[0].get("rev_yoy") is not None and fin_rows[1].get("rev_yoy") is not None:
            rev_accel = round(float(fin_rows[0]["rev_yoy"]) - float(fin_rows[1]["rev_yoy"]), 1)
        f0 = fin_rows[0] if fin_rows else {}
        q_dedt_v = f0.get("q_dedt")
        q_dedt_qoq_v = f0.get("q_dedt_qoq")
        q_dedt_yoy_v = f0.get("q_dedt_yoy")
        q_dedt_slope_v = f0.get("q_dedt_slope")
        q_dedt_turn_v = bool(f0.get("q_dedt_yoy_turn"))
        gm_qoq_v = f0.get("gm_qoq")
        m5_v, m20_v, e5_v = mf_lookup.get(code, (None, None, None))

        profile_rows.append({
            "trade_date": str(g["trade_date"].iloc[-1]),
            "ts_code": code,
            "name": str(sb_row.get("name") or (cpos[0].get("name") if cpos else "") or code),
            "industry": str(sb_row.get("industry") or ""),
            "list_date": str(sb_row.get("list_date") or ""),
            "close": round(last_px, 2),
            "ret5": r5,
            "ret20": r20,
            "ret60": r60,
            "drawdown60": dd60,
            "above_ma20": above_ma20,
            "pb": pb_val,
            "pe_ttm": pe_val,
            "dv_ttm": dv_val,
            "circ_mv": mv_val,
            "amt20": amt20_v,
            "pb_pct_3y": pb_pct_3y,
            "pe_pct_3y": pe_pct_3y,
            "latest_ann_date": latest_ann,
            "rev_accel": rev_accel,
            "q_dedt": q_dedt_v,
            "q_dedt_qoq": q_dedt_qoq_v,
            "q_dedt_yoy": q_dedt_yoy_v,
            "q_dedt_slope": q_dedt_slope_v,
            "q_dedt_yoy_turn": q_dedt_turn_v,
            "gm_qoq": gm_qoq_v,
            "mf5": m5_v,
            "mf20": m20_v,
            "elg5": e5_v,
            "role_tags": rtags,
            "risk_tags": xtags,
            "mainbz_date": mbz_date,
            "mainbz_json": json.dumps(mbz_items, ensure_ascii=False),
            "fin_json": json.dumps(fin_rows, ensure_ascii=False),
            "chain_positions_json": json.dumps(cpos, ensure_ascii=False),
            "counter_evidence_json": json.dumps(counter, ensure_ascii=False),
            "ann_count": len(anns),
            "risk_ann_count": len(risk_anns),
        })

    prof_df = pd.DataFrame(profile_rows)
    trend_df = pd.concat(trend_frames, ignore_index=True) if trend_frames else pd.DataFrame()

    if persist and not prof_df.empty:
        year = int(anchor[:4])
        prof_df["year"] = year
        prof_df["fetched_at"] = fetched_at
        replace_year_partition(
            prof_df, "research", PROFILE_DATASET,
            pk=("trade_date", "ts_code"), source="p10.company",
            drop_stale_years=True,
        )
        if not trend_df.empty:
            trend_df["year"] = trend_df["trade_date"].str[:4].astype(int)
            trend_df["fetched_at"] = fetched_at
            min_write_year = (year - 1) if int(anchor[5:7]) <= 2 else year
            trend_write = trend_df[trend_df["year"] >= min_write_year] if incremental_trend else trend_df
            for _y, chunk in trend_write.groupby("year"):
                replace_year_partition(
                    chunk, "research", TREND_DATASET,
                    pk=("trade_date", "ts_code"), source="p10.company",
                )
        if fetch_ann and not ann_df.empty:
            out_ann = ann_df.copy()
            out_ann["year"] = year
            out_ann["fetched_at"] = fetched_at
            replace_year_partition(
                out_ann, "research", ANN_DATASET,
                pk=("ts_code", "ann_date", "title"), source="cninfo",
                drop_stale_years=True,
            )

    return {
        "status": "ok",
        "anchor_date": anchor,
        "companies": int(len(prof_df)),
        "mainbz_covered": int(sum(1 for r in profile_rows if r["mainbz_date"])),
        "announcements": int(len(ann_df)),
        "trend_rows": int(len(trend_df)),
        "trend_mode": "incremental" if incremental_trend else "full",
    }
