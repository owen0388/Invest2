"""P8.5 状态区影子账本：只增不改 + 未来收益自动回填。

为什么要有它：驾驶舱给出的「右侧机会 / 左侧击球 / 风险预警」目前只是**规则判定**，
它们的真实胜率与赔率必须由未来样本自己长出来，不能靠回测历史（那段已被 BURNED_OOS 污染）。

三条纪律：

1. **只增不改**：同一交易日已冻结就返回 ``already_frozen``，绝不覆盖；
   冻结列（zone_label / 9 个布尔项 / board_close / etf_adj_close）在回填后必须一字不变，
   由 ``frozen_fingerprint`` 前后比对强制保证。
2. **只回填空列**：``backfill`` 只写 ``board_fwd_*`` / ``etf_fwd_*`` 四列，且只写空位。
3. **样本不足不报胜率**：某区样本 < 20 时返回 ``status='accumulating'``，不输出胜率数字。

价格口径：板块用 ``board_trend.close``（价格指数，不含分红），
ETF 用 ``etf_daily.close × etf_adj_factor``（全收益）——与 P7/P8 一致，不混用。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, replace_year_partition
from ..research.adj_utils import attach_adj_factor, last_factor_per_code
from .cockpit import evaluate
from .cockpit import ZONE_ORDER, load_snapshot

logger = get_logger(__name__)

DATASET = "p8_zone_shadow_log"
SEGMENT = "SHADOW_LIVE"
SHADOW_START = "2026-11-25"
HORIZONS = (20, 60)
MIN_SAMPLES = 20

FROZEN_COLUMNS = [
    "trade_date", "board_id", "board_name", "caliber", "level", "style",
    "zone_label", "opportunity_readiness", "risk_level",
    "cond_val_low", "cond_crowd_low", "cond_trend_turn", "cond_breadth_up", "cond_flow_ok",
    "flag_crowd_high", "flag_accel_high", "flag_breadth_div", "flag_leader_drop",
    "board_close", "etf_code", "etf_adj_close",
]
FWD_COLUMNS = ["board_fwd_20d", "board_fwd_60d", "etf_fwd_20d", "etf_fwd_60d"]


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None


def frozen_fingerprint(df: pd.DataFrame) -> str:
    """冻结列的内容指纹：回填前后必须一致，否则说明动到了不该动的列。"""
    from ..research.findings import table_fingerprint

    if df.empty:
        return ""
    cols = [c for c in FROZEN_COLUMNS if c in df.columns]
    return table_fingerprint(df[cols].sort_values(["trade_date", "board_id"]).reset_index(drop=True))


def load_log() -> pd.DataFrame:
    df = read_dataset(DATASET, "findings", date_col="trade_date")
    if df.empty:
        return df
    df = df.copy()
    df["trade_date"] = df["trade_date"].astype(str)
    return df.sort_values(["trade_date", "board_id"]).reset_index(drop=True)


def _etf_close_adj(day: str, codes: set[str]) -> dict[str, float]:
    """ETF 全收益收盘：``etf_daily.close × etf_adj_factor``。"""
    codes = {c for c in codes if c}
    if not codes:
        return {}
    px = read_dataset("etf_daily", "normalized", start=day, end=day, date_col="trade_date")
    if px.empty:
        return {}
    px = px[px["ts_code"].isin(codes)][["ts_code", "close"]].copy()
    px["close"] = pd.to_numeric(px["close"], errors="coerce")
    # 复权因子必须带**前置窗口**读取：只读当日，一旦当日因子晚到就会退回 1.0，
    # 把累计因子 3.x 的 ETF 记成 1.0，并且这个错值会写进「冻结后不覆盖」的影子
    # 账本里永久留存。这里回看 40 个自然日，取每只标的最后一个已知因子。
    lookback = (pd.Timestamp(day) - pd.Timedelta(days=40)).strftime("%Y-%m-%d")
    adj = read_dataset("etf_adj_factor", "normalized", start=lookback, end=day, date_col="trade_date")
    if not adj.empty:
        adj = adj[adj["ts_code"].isin(codes)][["ts_code", "trade_date", "adj_factor"]]
        last = last_factor_per_code(adj)
        px["adj_factor"] = px["ts_code"].map(last)
    else:
        px["adj_factor"] = np.nan
    px["adj_factor"] = pd.to_numeric(px["adj_factor"], errors="coerce").fillna(1.0)
    px["px"] = px["close"] * px["adj_factor"]
    return {str(c): float(v) for c, v in zip(px["ts_code"], px["px"]) if v is not None and np.isfinite(v)}


def freeze(day: str | None = None, *, persist: bool = True) -> dict[str, Any]:
    """冻结某日全部板块的状态区。已冻结则原样返回，不覆盖。"""
    snap = load_snapshot(day)
    if not snap.empty and str(snap["trade_date"].iloc[0]) < SHADOW_START:
        return {"status": "before_shadow_start", "trade_date": str(snap["trade_date"].iloc[0]),
                "appended": 0,
                "note": f"影子账本只从 {SHADOW_START} 起冻结；更早的日期属于 BURNED_OOS，不得混入干净样本"}
    if snap.empty:
        return {"status": "no_snapshot", "trade_date": day, "appended": 0}
    day = str(snap["trade_date"].iloc[0])

    log = load_log()
    if not log.empty and day in set(log["trade_date"]):
        return {"status": "already_frozen", "trade_date": day, "appended": 0,
                "rows": int((log["trade_date"] == day).sum())}

    trend = read_dataset("board_trend", "research", start=day, end=day, date_col="trade_date")
    close_map = {}
    if not trend.empty:
        close_map = {str(b): _num(c) for b, c in zip(trend["board_id"], trend["close"])}

    codes = {str(c) for c in snap.get("etf_code", pd.Series(dtype=object)).dropna().unique()}
    etf_map = _etf_close_adj(day, codes)

    out = snap[[c for c in FROZEN_COLUMNS if c in snap.columns]].copy()
    out["board_close"] = out["board_id"].map(close_map)
    out["etf_adj_close"] = out["etf_code"].map(lambda c: etf_map.get(str(c)) if pd.notna(c) else None)
    for c in FWD_COLUMNS:
        out[c] = np.nan
    out["segment"] = SEGMENT
    out["frozen_at"] = now_utc_iso()
    out["source"] = "p8.zone_shadow"
    out["fetched_at"] = out["frozen_at"]
    out["year"] = pd.to_datetime(out["trade_date"]).dt.year
    out = out[[*FROZEN_COLUMNS, *FWD_COLUMNS, "segment", "frozen_at", "source", "fetched_at", "year"]]

    if persist:
        allrows = pd.concat([log, out], ignore_index=True) if not log.empty else out
        allrows["year"] = pd.to_datetime(allrows["trade_date"]).dt.year
        for _y, chunk in allrows.groupby("year"):
            replace_year_partition(chunk, "findings", DATASET,
                                   pk=("trade_date", "board_id"), source="p8.zone_shadow")
        logger.info("zone shadow frozen: %s rows=%d", day, len(out))
    return {"status": "frozen", "trade_date": day, "appended": int(len(out)),
            "zone_counts": out["zone_label"].value_counts().to_dict()}


def _forward_returns(series: pd.DataFrame, t0: str, t1: str) -> float | None:
    """按「该标的自身交易日序列」取位置，避免停牌/停更造成错位。"""
    s = series.dropna()
    if s.empty:
        return None
    dates = list(s["trade_date"].astype(str))
    if t0 not in dates or t1 not in dates:
        return None
    v0 = _num(s.loc[s["trade_date"].astype(str) == t0, "px"].iloc[0])
    v1 = _num(s.loc[s["trade_date"].astype(str) == t1, "px"].iloc[0])
    if not v0 or v1 is None:
        return None
    return v1 / v0 - 1.0


def _calendar() -> list[str]:
    t = read_dataset("board_trend", "research", date_col="trade_date")
    return sorted({str(d) for d in t["trade_date"].unique()}) if not t.empty else []


def backfill_frame(log: pd.DataFrame, calendar: list[str] | None = None) -> tuple[pd.DataFrame, int]:
    """纯计算：给冻结记录回填 fwd 列，返回 (新表, 回填格子数)。

    单独抽出来是为了能在**历史锚点**上测回填正确性——真账本只从 2026-11-25 起，
    等不到 20 个交易日就没法验证 20 日收益算得对不对。
    """
    if log.empty:
        return log, 0
    out = _backfill_impl(log, calendar or _calendar())
    return out, int(out.attrs.get("filled", 0))


def backfill(*, persist: bool = True) -> dict[str, Any]:
    """为已满 20/60 个交易日的冻结记录回填真实收益。只写空的 fwd 列。"""
    log = load_log()
    if log.empty:
        return {"status": "empty", "filled": 0}

    before = frozen_fingerprint(log)
    cal = _calendar()
    if not cal:
        return {"status": "no_calendar", "filled": 0}

    # 只处理「还有空 fwd 列」的日期；未来不足 20 个交易日的一律跳过
    pending = log[log[[c for c in FWD_COLUMNS]].isna().any(axis=1)]
    if pending.empty:
        return {"status": "nothing_to_fill", "filled": 0, "frozen_unchanged": True}

    out = _backfill_impl(log, cal)
    filled = int(out.attrs.get("filled", 0))
    # _backfill_impl 返回的表已含 fwd 值；下面只做落盘与指纹校验
    after = frozen_fingerprint(out)
    if before != after:
        raise RuntimeError("回填改动了冻结列，拒绝写入（只允许写 fwd_* 空列）")
    if persist and filled:
        out = out.copy()
        out["year"] = pd.to_datetime(out["trade_date"]).dt.year
        for _y, chunk in out.groupby("year"):
            replace_year_partition(chunk, "findings", DATASET,
                                   pk=("trade_date", "board_id"), source="p8.zone_shadow")
    return {"status": "ok", "filled": filled, "targets": list(out.attrs.get("targets", [])),
            "frozen_unchanged": True, "frozen_fingerprint": before}


def _backfill_impl(log: pd.DataFrame, cal: list[str]) -> pd.DataFrame:
    """回填实现（只写 fwd 空列）。用 attrs 携带统计信息。"""
    pos = {d: i for i, d in enumerate(cal)}
    last = cal[-1] if cal else ""

    pending = log[log[[c for c in FWD_COLUMNS]].isna().any(axis=1)]
    targets = sorted({d for d in pending["trade_date"].unique()
                      if d in pos and pos[last] - pos[d] >= min(HORIZONS)})

    boards = read_dataset("board_trend", "research", date_col="trade_date")
    boards = boards[["trade_date", "board_id", "close"]].copy()
    boards["trade_date"] = boards["trade_date"].astype(str)
    boards["px"] = pd.to_numeric(boards["close"], errors="coerce")
    bmap = {b: g.sort_values("trade_date") for b, g in boards.groupby("board_id", observed=True)}

    etf_px = read_dataset("etf_daily", "normalized", date_col="trade_date")
    etf_adj = read_dataset("etf_adj_factor", "normalized", date_col="trade_date")
    emap: dict[str, pd.DataFrame] = {}
    if not etf_px.empty:
        e = etf_px[["ts_code", "trade_date", "close"]].copy()
        e["close"] = pd.to_numeric(e["close"], errors="coerce")
        e = attach_adj_factor(e, etf_adj[["ts_code", "trade_date", "adj_factor"]])
        e["px"] = e["close"] * e["adj_factor"]
        emap = {k: g.sort_values("trade_date") for k, g in e.groupby("ts_code", observed=True)}

    filled = 0
    log_idx = log.set_index(["trade_date", "board_id"])
    for d in targets:
        i = pos[d]
        for h in HORIZONS:
            if i + h >= len(cal):
                continue
            t1 = cal[i + h]
            col_b, col_e = f"board_fwd_{h}d", f"etf_fwd_{h}d"
            rows = log[log["trade_date"] == d]
            for r in rows.itertuples(index=False):
                key = (d, r.board_id)
                if key not in log_idx.index:
                    continue
                if pd.notna(log_idx.loc[key, col_b]) and pd.notna(log_idx.loc[key, col_e]):
                    continue
                bser = bmap.get(r.board_id)
                if bser is not None and pd.isna(log_idx.loc[key, col_b]):
                    v = _forward_returns(bser, d, t1)
                    if v is not None:
                        log_idx.loc[key, col_b] = v
                        filled += 1
                code = r.etf_code
                if pd.notna(code) and code and pd.isna(log_idx.loc[key, col_e]):
                    eser = emap.get(str(code))
                    if eser is not None:
                        v = _forward_returns(eser, d, t1)
                        if v is not None:
                            log_idx.loc[key, col_e] = v
                            filled += 1

    out = log_idx.reset_index()
    out.attrs["filled"] = filled
    out.attrs["targets"] = targets
    return out


def stats(*, persist: bool = False) -> dict[str, Any]:
    """按状态区统计活体胜率与赔率（仅 2026-11-25 起的干净影子样本）。"""
    log = load_log()
    if log.empty:
        # 结构必须与有数据时一致，否则前端要为空表单独写一套分支
        zeros = []
        for zone in ZONE_ORDER:
            rec = {"zone_label": zone, "n": 0, "status": "accumulating"}
            for h in HORIZONS:
                rec[f"n_{h}d"] = 0
                rec[f"win_rate_{h}d"] = None
                rec[f"avg_ret_{h}d"] = None
                rec[f"odds_{h}d"] = None
            zeros.append(rec)
        return {"status": "accumulating", "start": SHADOW_START, "days": 0, "samples": 0,
                "min_samples": MIN_SAMPLES, "zones": zeros,
                "note": "影子账本尚未冻结任何记录（自 2026-11-25 起每日冻结）。"}
    df = log[log["trade_date"] >= SHADOW_START].copy()
    days = int(df["trade_date"].nunique())

    rows = []
    for zone in ZONE_ORDER:
        sub = df[df["zone_label"] == zone]
        rec: dict[str, Any] = {"zone_label": zone, "n": int(len(sub))}
        for h in HORIZONS:
            col = f"board_fwd_{h}d"
            vals = pd.to_numeric(sub.get(col), errors="coerce").dropna()
            n = int(len(vals))
            rec[f"n_{h}d"] = n
            if n == 0:
                rec[f"win_rate_{h}d"] = None
                rec[f"avg_ret_{h}d"] = None
                rec[f"odds_{h}d"] = None
                continue
            wins = vals[vals > 0]
            losses = vals[vals <= 0]
            rec[f"win_rate_{h}d"] = round(float((vals > 0).mean()), 4)
            rec[f"avg_ret_{h}d"] = round(float(vals.mean()), 5)
            if len(wins) and len(losses) and abs(float(losses.mean())) > 1e-12:
                rec[f"odds_{h}d"] = round(float(wins.mean()) / abs(float(losses.mean())), 4)
            else:
                rec[f"odds_{h}d"] = None
        rec["status"] = "ok" if rec["n"] >= MIN_SAMPLES else "accumulating"
        rows.append(rec)

    total = int(len(df))
    # 顶层状态按「每个有样本的区都够 20」来判：只要有一区样本不足，
    # 整块统计就不能当结论用——不能因为别的区样本多就让弱区混过去
    with_data = [r for r in rows if r["n"] > 0]
    may_publish = bool(with_data) and all(r["status"] == "ok" for r in with_data)
    payload = {
        "status": "ok" if may_publish else "accumulating",
        "start": SHADOW_START,
        "days": days,
        "samples": total,
        "min_samples": MIN_SAMPLES,
        "zones": rows,
        "note": ("样本不足 20 时只报累积进度，不报胜率——"
                 "用 3~5 个样本算出来的胜率是噪声，报出来就是误导。"),
    }
    if persist:
        import json

        from ..db.lake import layer_dir

        path = layer_dir("findings") / "p8_zone_shadow_stats.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def evaluate_zone_of(row: dict[str, Any]) -> dict[str, Any]:
    """给测试用的单行重算入口（不落库）。"""
    return evaluate(row)
