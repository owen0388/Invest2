"""主力策略前瞻活体影子账本（Phase 4：双轨去重 + 显式买卖单边成本 + 真实 T+1 开盘回填）。

设计原则：
1. **显式拆分买卖单边成本**（A 股 2023-08-28 印花税减半后现行口径）：
   - 买入单边 `buy_cost_rate = 0.00106`（佣金万2.5 + 过户费万0.1 + 滑点8bps，免印花税）
   - 卖出单边 `sell_cost_rate = 0.00156`（佣金万2.5 + 过户费万0.1 + 印花税万5 + 滑点8bps；ETF免印花税为 `0.00106`）
   - 统一乘法净收益：`net_ret = (exit_px * (1 - sell_cost)) / (entry_px * (1 + buy_cost)) - 1`
2. **双轨去重（绝不物理删除原始触发）**：
   - 每条原始触发完整落盘，按 `(strategy_code, ts_code)` 维护 20 交易日冷却窗口：
     - 窗口外首次触发标记 `is_dedup_entry = True`，并记录 `cooldown_until`；
     - 窗口内连续触发仍完整保留（不丢失真实触发频率），标记 `is_dedup_entry = False` 并累加 `streak_day`；
     - 冷却期满后若重新满足触发条件，允许作为新一轮独立事件记为 `is_dedup_entry = True`。
3. **只增不改，零未来函数**：
   - 每个 `signal_date` 冻结后不可覆盖历史记录；仅当 `T+1 / T+5 / T+20 / T+60` 真实行情到达后，
     从原始 `stock_daily + stock_adj_factor` 回填 T+1 开盘价（剔除一字涨停买不进）与真实毛/净收益。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition

DATASET = "p8_strategy_shadow_log"
LAYER = "findings"
STRATEGY_VERSION = "v2.0-20261218"
COOLDOWN_DAYS = 20

# 显式拆分买卖单边成本（禁止黑盒合并）
EXECUTION_COST_SPEC: dict[str, dict[str, float]] = {
    "stock": {
        "buy_commission": 0.00025,
        "buy_transfer": 0.00001,
        "buy_slippage": 0.00080,
        "buy_stamp_duty": 0.0,
        "buy_total": 0.00106,
        "sell_commission": 0.00025,
        "sell_transfer": 0.00001,
        "sell_slippage": 0.00080,
        "sell_stamp_duty": 0.00050,
        "sell_total": 0.00156,
    },
    "etf": {
        "buy_commission": 0.00025,
        "buy_transfer": 0.00001,
        "buy_slippage": 0.00080,
        "buy_stamp_duty": 0.0,
        "buy_total": 0.00106,
        "sell_commission": 0.00025,
        "sell_transfer": 0.00001,
        "sell_slippage": 0.00080,
        "sell_stamp_duty": 0.0,
        "sell_total": 0.00106,
    },
}

TRACKED_STRATEGIES: dict[str, dict[str, str]] = {
    "GC_PRO": {"label": "黄金冰点 Pro", "kind": "buy", "asset_type": "stock"},
    "GOLDEN_CAP": {"label": "全市场黄金冰点", "kind": "buy", "asset_type": "stock"},
    "DIVIDEND_DIP": {"label": "高股息低估买阴", "kind": "buy", "asset_type": "stock"},
    "DOUBLE_ICE": {"label": "股期双冰点共振", "kind": "buy", "asset_type": "stock"},
    "EXTREME_BOTTOM_TURN": {"label": "商品极寒底反转", "kind": "buy", "asset_type": "stock"},
    "LOW_WAVE1_BREAK": {"label": "期货低位第1浪起爆", "kind": "buy", "asset_type": "stock"},
    "HIGH_TOP_ESCAPE": {"label": "周期高位逃顶警报", "kind": "warn", "asset_type": "stock"},
}


def compute_net_return(
    entry_px: float | None,
    exit_px: float | None,
    asset_type: str = "stock",
) -> tuple[float | None, float, float, float | None]:
    """按显式买卖单边成本计算 (gross_ret, buy_cost_rate, sell_cost_rate, net_ret)。"""
    spec = EXECUTION_COST_SPEC.get(asset_type, EXECUTION_COST_SPEC["stock"])
    b_rate = float(spec["buy_total"])
    s_rate = float(spec["sell_total"])
    if (
        entry_px is None or exit_px is None
        or not np.isfinite(entry_px) or not np.isfinite(exit_px)
        or entry_px <= 0 or exit_px <= 0
    ):
        return None, b_rate, s_rate, None
    gross = float(exit_px / entry_px - 1.0)
    net = float((exit_px * (1.0 - s_rate)) / (entry_px * (1.0 + b_rate)) - 1.0)
    return gross, b_rate, s_rate, net


def _load_trade_calendar() -> list[str]:
    try:
        cal = read_dataset("trade_cal", "normalized")
        if not cal.empty and "cal_date" in cal.columns and "is_open" in cal.columns:
            op = cal[cal["is_open"].astype(str) == "1"]["cal_date"].astype(str)
            return sorted({
                f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d[:10]
                for d in op
            })
    except Exception:  # noqa: BLE001
        pass
    return []


def _offset_cal_date(day: str, offset: int, cal: list[str]) -> str:
    if not cal or day not in cal:
        return ""
    pos = cal.index(day)
    nxt = pos + offset
    return cal[nxt] if 0 <= nxt < len(cal) else ""


def _read_existing() -> pd.DataFrame:
    try:
        df = read_dataset(DATASET, LAYER, date_col="signal_date")
        if not df.empty:
            df["signal_date"] = df["signal_date"].astype(str).str[:10]
        return df
    except Exception:  # noqa: BLE001
        return pd.DataFrame()


def _save_all(df: pd.DataFrame) -> None:
    if df.empty:
        return
    out = df.copy()
    out["year"] = out["signal_date"].astype(str).str[:4].astype(int)
    replace_year_partition(
        out,
        LAYER,
        DATASET,
        pk=("signal_date", "strategy_code", "ts_code"),
        year_col="year",
        source=f"p8:strategy_shadow:{STRATEGY_VERSION}",
        drop_stale_years=False,
    )


def apply_dedup_state(
    new_rows: list[dict[str, Any]],
    existing: pd.DataFrame,
    signal_date: str,
    cal: list[str],
    cooldown_days: int = COOLDOWN_DAYS,
) -> list[dict[str, Any]]:
    """纯函数：基于历史已冻结记录，为当日原始触发标注 is_dedup_entry / cooldown_until / streak_day。"""
    prev_day = _offset_cal_date(signal_date, -1, cal)
    cool_end = _offset_cal_date(signal_date, cooldown_days, cal)

    # 历史 (strategy_code, ts_code) -> (最近一次 is_dedup_entry=True 的 cooldown_until, 昨日 streak_day)
    active_cool: dict[tuple[str, str], str] = {}
    prev_streak: dict[tuple[str, str], int] = {}

    if not existing.empty:
        hist = existing[existing["signal_date"] < signal_date].sort_values("signal_date")
        for _, r in hist.iterrows():
            k = (str(r["strategy_code"]), str(r["ts_code"]))
            sd = str(r["signal_date"])
            if bool(r.get("is_dedup_entry")):
                cu = str(r.get("cooldown_until") or "")
                if not cu and cal and sd in cal:
                    cu = _offset_cal_date(sd, cooldown_days, cal)
                if cu:
                    active_cool[k] = cu
            if prev_day and sd == prev_day:
                prev_streak[k] = int(r.get("streak_day") or 1)

    enriched: list[dict[str, Any]] = []
    for row in new_rows:
        k = (str(row["strategy_code"]), str(row["ts_code"]))
        cu_prev = active_cool.get(k, "")
        in_cooldown = bool(cu_prev and signal_date < cu_prev)
        is_entry = not in_cooldown
        streak = prev_streak.get(k, 0) + 1
        enriched.append({
            **row,
            "is_dedup_entry": bool(is_entry),
            "cooldown_until": cool_end if is_entry else cu_prev,
            "streak_day": int(streak),
        })
    return enriched


def _collect_day_triggers(anchor: str) -> list[dict[str, Any]]:
    """采集 anchor 当日全部主力策略的原始触发记录（严格只读当前锚点视图）。"""
    from . import commodity_api, strategies, views

    mr_row: dict[str, Any] = {}
    if views.table_exists("v_market_regime"):
        mdf = views.query("SELECT * FROM v_market_regime WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 1", [anchor])
        if not mdf.empty:
            mr_row = views.records(mdf)[0]
    mkt_code = str(mr_row.get("mkt_regime_code") or "")

    # 股票简称字典
    name_map: dict[str, str] = {}
    if views.table_exists("v_company_profile"):
        ndf = views.query(
            "SELECT ts_code, name FROM v_company_profile "
            "WHERE trade_date = (SELECT max(trade_date) FROM v_company_profile)"
        )
        name_map = {str(r["ts_code"]): str(r.get("name") or r["ts_code"]) for r in views.records(ndf)}

    raw_rows: list[dict[str, Any]] = []
    seen_key: set[tuple[str, str]] = set()
    ts_now = now_utc_iso()
    spec_s = EXECUTION_COST_SPEC["stock"]

    def _add(scode: str, ts_code: str, stock_name: str, fut_code: str, reason: str, ret5: float | None):
        if (scode, ts_code) in seen_key:
            return
        seen_key.add((scode, ts_code))
        meta = TRACKED_STRATEGIES[scode]
        raw_rows.append({
            "signal_date": anchor,
            "strategy_version": STRATEGY_VERSION,
            "strategy_code": scode,
            "strategy_label": meta["label"],
            "kind": meta["kind"],
            "asset_type": meta["asset_type"],
            "ts_code": ts_code,
            "stock_name": stock_name or name_map.get(ts_code, ts_code),
            "fut_code": fut_code,
            "trigger_reason": reason,
            "mkt_regime_code": mkt_code,
            "ret5_at_signal": None if ret5 is None else round(float(ret5), 4),
            "buy_cost_rate": float(spec_s["buy_total"]),
            "sell_cost_rate": float(spec_s["sell_total"]),
            "entry_date": None,
            "entry_open_bwd": np.nan,
            "entry_buyable": None,
            "gross_ret_5d": np.nan,
            "net_ret_5d": np.nan,
            "gross_ret_20d": np.nan,
            "net_ret_20d": np.nan,
            "gross_ret_60d": np.nan,
            "net_ret_60d": np.nan,
            "frozen_at": ts_now,
        })

    # 1. 个股策略（黄金冰点 / 黄金冰点 Pro / 高股息低估买阴）
    sigs_map, tel_map = strategies.evaluate_stock_strategies(anchor, is_replay=False, market_regime=mr_row)
    if views.table_exists("v_empirical_stock"):
        ecols = set(views.query("SELECT * FROM v_empirical_stock LIMIT 0").columns)
        ab_clause = (
            "AND pb_pit IS NOT NULL AND pb_pit <= 5.0 "
            "AND pb_cs_pit IS NOT NULL AND pb_cs_pit <= 0.75 "
            "AND pb_pct_pit IS NOT NULL AND pb_pct_pit <= 0.40 "
            "AND runup2y_pit IS NOT NULL AND runup2y_pit < 4.5"
            if {"pb_pit", "pb_cs_pit", "pb_pct_pit", "runup2y_pit"}.issubset(ecols)
            else ""
        )
        gdf = views.query(
            "SELECT ts_code, name, valuation_odds FROM v_empirical_stock "
            "WHERE trade_date = (SELECT max(trade_date) FROM v_empirical_stock) "
            f"AND rhythm_code = 'GOLDEN_CAPITULATION' AND risk_gate IN ('PASS', 'CAUTION') {ab_clause}"
        )
        for r in views.records(gdf):
            tc = str(r["ts_code"])
            tel = tel_map.get(tc) or {}
            _add(
                "GOLDEN_CAP", tc, str(r.get("name") or ""), "",
                f"黄金冰点·资金吸筹 (估值分位 {r.get('valuation_odds')})",
                tel.get("ret5"),
            )

    for tc, sigs in sigs_map.items():
        tel = tel_map.get(tc) or {}
        for s in sigs:
            grp = str(s.get("group") or "")
            sc = str(s.get("code") or "")
            if grp == "GOLDEN_CAP_PRO":
                _add("GC_PRO", tc, name_map.get(tc, tc), "", str(s.get("reason") or s.get("label")), tel.get("ret5"))
            elif sc == "DIVIDEND_DIP":
                _add("DIVIDEND_DIP", tc, name_map.get(tc, tc), "", str(s.get("reason") or s.get("label")), tel.get("ret5"))

    # 2. 商品周期雷达 4 信号（股期双冰点 / 极寒底反转 / 低位第1浪 / 高位逃顶警报）
    try:
        comm = commodity_api.list_commodities_payload(as_of=anchor, show_future=False)
        for scode in ("DOUBLE_ICE", "EXTREME_BOTTOM_TURN", "LOW_WAVE1_BREAK", "HIGH_TOP_ESCAPE"):
            for h in (comm.get("radar") or {}).get(scode) or []:
                tc = str(h.get("ts_code") or "")
                if not tc:
                    continue
                _add(
                    scode, tc, str(h.get("stock_name") or ""), str(h.get("fut_code") or ""),
                    f"{h.get('fut_name')} · {h.get('proof') or ''}",
                    None,
                )
    except Exception:  # noqa: BLE001
        pass

    return raw_rows


def freeze_strategy_shadow(anchor_date: str | None = None) -> dict[str, Any]:
    """冻结当日主力策略原始与去重信号（幂等：同一 signal_date 不重复写入）。"""
    from . import views

    anchor = anchor_date
    if not anchor and views.table_exists("v_empirical_stock"):
        m = views.query("SELECT max(trade_date) AS d FROM v_empirical_stock")
        if not m.empty and pd.notna(m["d"].iloc[0]):
            anchor = str(m["d"].iloc[0])[:10]
    if not anchor:
        return {"status": "no_anchor", "appended": 0}

    existing = _read_existing()
    if not existing.empty and (existing["signal_date"] == anchor).any():
        sub = existing[existing["signal_date"] == anchor]
        return {
            "status": "already_frozen",
            "signal_date": anchor,
            "appended": 0,
            "raw_count": int(len(sub)),
            "dedup_count": int(sub["is_dedup_entry"].astype(bool).sum()),
        }

    raw_rows = _collect_day_triggers(anchor)
    if not raw_rows:
        return {"status": "empty_day", "signal_date": anchor, "appended": 0}

    cal = _load_trade_calendar()
    enriched = apply_dedup_state(raw_rows, existing, anchor, cal, cooldown_days=COOLDOWN_DAYS)
    new_df = pd.DataFrame(enriched)
    merged = pd.concat([existing, new_df], ignore_index=True) if not existing.empty else new_df
    _save_all(merged)

    return {
        "status": "frozen",
        "signal_date": anchor,
        "version": STRATEGY_VERSION,
        "appended": int(len(new_df)),
        "dedup_entries": int(new_df["is_dedup_entry"].astype(bool).sum()),
        "total_rows": int(len(merged)),
    }


def backfill_strategy_shadow() -> dict[str, Any]:
    """从原始 stock_daily + stock_adj_factor 回填已到期的 T+1 开盘价与 5/20/60 日毛/净收益。"""
    df = _read_existing()
    if df.empty:
        return {"status": "empty", "filled": 0}

    need = df["net_ret_60d"].isna() | df["entry_open_bwd"].isna()
    if not need.any():
        return {"status": "up_to_date", "filled": 0}

    min_d = str(df.loc[need, "signal_date"].min())
    codes = sorted(df.loc[need, "ts_code"].astype(str).unique().tolist())

    sd = read_dataset("stock_daily", "normalized", start=min_d, date_col="trade_date")
    af = read_dataset("stock_adj_factor", "normalized", start=min_d, date_col="trade_date")
    if sd.empty:
        return {"status": "no_daily", "filled": 0}

    sd = sd[sd["ts_code"].isin(codes)].copy()
    sd["trade_date"] = sd["trade_date"].astype(str).str[:10]
    af = af[af["ts_code"].isin(codes)].copy() if not af.empty else pd.DataFrame(columns=["ts_code", "trade_date", "adj_factor"])
    if not af.empty:
        af["trade_date"] = af["trade_date"].astype(str).str[:10]

    px = sd[["ts_code", "trade_date", "open", "close"]].merge(
        af[["ts_code", "trade_date", "adj_factor"]], on=["ts_code", "trade_date"], how="left"
    ).sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    px["adj_factor"] = px.groupby("ts_code", observed=True)["adj_factor"].ffill().fillna(1.0)
    px["open_bwd"] = pd.to_numeric(px["open"], errors="coerce") * px["adj_factor"]
    px["close_bwd"] = pd.to_numeric(px["close"], errors="coerce") * px["adj_factor"]

    by_code: dict[str, pd.DataFrame] = {c: g.reset_index(drop=True) for c, g in px.groupby("ts_code", observed=True)}

    filled = 0
    for idx_i, row in df[need].iterrows():
        c = str(row["ts_code"])
        sdate = str(row["signal_date"])
        g = by_code.get(c)
        if g is None or g.empty:
            continue
        dates = g["trade_date"].tolist()
        # 找 signal_date 当日或之前最后一个收盘价，与之后的 T+1/T+5/T+20/T+60
        pos_after = [i for i, d in enumerate(dates) if d > sdate]
        if not pos_after:
            continue
        i_entry = pos_after[0]
        entry_open = float(g["open_bwd"].iloc[i_entry]) if pd.notna(g["open_bwd"].iloc[i_entry]) else None
        if not entry_open or entry_open <= 0:
            continue

        # 检查是否次日开盘一字涨停（相对信号日收盘跳空 >= +9.2% 视为买不进）
        pos_sig = [i for i, d in enumerate(dates) if d <= sdate]
        buyable = True
        if pos_sig:
            sig_close = float(g["close_bwd"].iloc[pos_sig[-1]])
            if sig_close > 0 and (entry_open / sig_close - 1.0) >= 0.092:
                buyable = False

        if pd.isna(row["entry_open_bwd"]):
            df.at[idx_i, "entry_date"] = dates[i_entry]
            df.at[idx_i, "entry_open_bwd"] = round(entry_open, 4)
            df.at[idx_i, "entry_buyable"] = bool(buyable)
            filled += 1

        atype = str(row.get("asset_type") or "stock")
        for h, col_g, col_n in (
            (5, "gross_ret_5d", "net_ret_5d"),
            (20, "gross_ret_20d", "net_ret_20d"),
            (60, "gross_ret_60d", "net_ret_60d"),
        ):
            if pd.notna(df.at[idx_i, col_n]):
                continue
            i_exit = i_entry + h - 1  # T+1 买入，持有至 T+h 收盘
            if i_exit < len(g):
                exit_px = float(g["close_bwd"].iloc[i_exit]) if pd.notna(g["close_bwd"].iloc[i_exit]) else None
                gr, br, sr, nr = compute_net_return(entry_open, exit_px, atype)
                if nr is not None:
                    df.at[idx_i, col_g] = round(gr, 5)
                    df.at[idx_i, col_n] = round(nr, 5)
                    df.at[idx_i, "buy_cost_rate"] = br
                    df.at[idx_i, "sell_cost_rate"] = sr
                    filled += 1

    if filled > 0:
        _save_all(df)
    return {"status": "ok", "filled": int(filled), "total_rows": int(len(df))}


def strategy_shadow_summary(limit: int = 120) -> dict[str, Any]:
    """返回前瞻活体策略账本汇总（双轨：去重独立事件统计 + 原始触发计数）与最近明细。"""
    from . import views

    if not views.table_exists("v_strategy_shadow"):
        return {
            "version": STRATEGY_VERSION,
            "cooldown_days": COOLDOWN_DAYS,
            "cost_spec": EXECUTION_COST_SPEC,
            "days": 0,
            "raw_total": 0,
            "dedup_total": 0,
            "by_strategy": [],
            "rows": [],
        }

    df = views.query("SELECT * FROM v_strategy_shadow ORDER BY signal_date DESC, strategy_code, ts_code")
    if df.empty:
        return {
            "version": STRATEGY_VERSION,
            "cooldown_days": COOLDOWN_DAYS,
            "cost_spec": EXECUTION_COST_SPEC,
            "days": 0,
            "raw_total": 0,
            "dedup_total": 0,
            "by_strategy": [],
            "rows": [],
        }

    df["is_dedup_entry"] = df["is_dedup_entry"].fillna(False).astype(bool)
    by_strat: list[dict[str, Any]] = []
    for scode, meta in TRACKED_STRATEGIES.items():
        sub = df[df["strategy_code"] == scode]
        if sub.empty:
            continue
        ded = sub[sub["is_dedup_entry"] & (sub["entry_buyable"].fillna(True).astype(bool))]
        def _hstats(col: str) -> dict[str, Any]:
            s = pd.to_numeric(ded[col], errors="coerce").dropna()
            if s.empty:
                return {"n": 0, "win": None, "med": None}
            return {"n": int(len(s)), "win": round(float((s > 0).mean()), 4), "med": round(float(s.median()), 4)}

        by_strat.append({
            "strategy_code": scode,
            "strategy_label": meta["label"],
            "kind": meta["kind"],
            "raw_triggers": int(len(sub)),
            "dedup_entries": int(sub["is_dedup_entry"].sum()),
            "d5": _hstats("net_ret_5d"),
            "d20": _hstats("net_ret_20d"),
            "d60": _hstats("net_ret_60d"),
        })

    return {
        "version": STRATEGY_VERSION,
        "cooldown_days": COOLDOWN_DAYS,
        "cost_spec": EXECUTION_COST_SPEC,
        "start_date": str(df["signal_date"].min()),
        "latest_date": str(df["signal_date"].max()),
        "days": int(df["signal_date"].nunique()),
        "raw_total": int(len(df)),
        "dedup_total": int(df["is_dedup_entry"].sum()),
        "by_strategy": by_strat,
        "rows": views.records(df.head(limit)),
    }
