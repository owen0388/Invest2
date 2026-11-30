"""P7 编排：角色画像 → 三载体对比 → 双层归因 → 执行约束审计。

主证据是 **IS 段（2020-01-02 ~ 2024-06-30）**；2024-07-01 之后一律打 ``BURNED_OOS``。
板块切换节奏唯一：W-buffer（P6 预注册，Top2 进 / Top5 出），三载体共用同一序列。
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset, replace_year_partition, upsert_year_partition
from .backtest import BtContext, _metrics
from .p7_engine import (
    TOP_N_CHOICES,
    _load_market_panel,
    build_stock_plan,
    compile_panel,
    load_selections,
    simulate_stock_portfolio,
    simulate_vehicle,
)
from .roles import ROLE_ORDER, build_role_snapshot
from .splits import RANDOM_SEED_COUNT

logger = get_logger(__name__)

ROLE_DATASET = "p7_role_snapshot"
COMPARE_DATASET = "p7_vehicle_compare"
ATTR_DATASET = "p7_attribution"
AUDIT_DATASET = "p7_exec_audit"

SEGMENTS_P7 = (("IS", "IS"), ("BURNED_OOS", "OOS"))
BENCH = "000300"


def _seg_label(key: str) -> str:
    return "BURNED_OOS" if key == "OOS" else key


def _board_random_mean(segment_label: str) -> float | None:
    """板块级随机对照均值（P6 已用 1000 固定种子算好，直接复用同一批数字）。"""
    df = read_dataset("p6_turnover_diag", "findings")
    if df.empty:
        return None
    sub = df[(df["group"] == "W-buffer") & (df["segment"] == segment_label)]
    if sub.empty:
        return None
    return float(sub["random_mean"].iloc[0]) if pd.notna(sub["random_mean"].iloc[0]) else None


def _board_random_p992(segment_label: str) -> float | None:
    df = read_dataset("p6_turnover_diag", "findings")
    if df.empty:
        return None
    sub = df[(df["group"] == "W-buffer") & (df["segment"] == segment_label)]
    if sub.empty:
        return None
    return float(sub["random_p99_2"].iloc[0]) if pd.notna(sub["random_p99_2"].iloc[0]) else None


def run_p7(
    ctx: BtContext,
    *,
    persist: bool = True,
    seeds: int = RANDOM_SEED_COUNT,
    roles_frame: pd.DataFrame | None = None,
) -> dict[str, Any]:
    fetched_at = now_utc_iso()
    sel_is = load_selections("IS")
    sel_oos = load_selections("BURNED_OOS")
    all_sel = pd.concat([sel_is, sel_oos], ignore_index=True)
    if all_sel.empty:
        return {"status": "no_selection"}

    # ---- 1) 角色画像（两段一起算，避免重复读盘）----
    roles = roles_frame if roles_frame is not None else build_role_snapshot(all_sel, calendar=ctx.dates)
    if roles.empty:
        return {"status": "no_roles"}

    if persist:
        out = roles.copy()
        out["year"] = out["trade_date"].str[:4].astype(int)
        out["source"] = "p7.roles"
        out["fetched_at"] = fetched_at
        # is_st / neg_forecast 是排雷的两个输入，必须一起落盘——否则外部无法独立复算标签，
        # 角色审计就只能「看代码相信」，不算可复核
        keep = ["trade_date", "board_id", "ts_code", "ret20", "dd20", "circ_mv", "amt20",
                "roe_yearly", "np_yoy", "profit_dedt", "debt_to_assets", "n_cashflow_act",
                "is_st", "neg_forecast",
                "is_leader", "is_core", "is_elastic", "is_follow", "is_excluded",
                "source", "fetched_at", "year"]
        # 多分区数据表用 upsert：replace 会按年删除，7 个分区 × 多次调用会累积成
        # 大批量删除，触发沙箱保护。这里的键能唯一确定内容，不需要整分区替换。
        for _y, chunk in out[[c for c in keep if c in out.columns]].groupby("year"):
            upsert_year_partition(
                chunk, "research", ROLE_DATASET, pk=("trade_date", "board_id", "ts_code"),
                source="p7.roles",
            )

    rows: list[dict] = []
    periods_all: list[dict] = []
    audit: dict[str, Any] = {}

    for seg_label, seg_key in SEGMENTS_P7:
        sel = sel_is if seg_key == "IS" else sel_oos
        if sel.empty:
            continue

        # ---- 载体 A：板块指数 ----
        board_out = simulate_vehicle(ctx, sel, vehicle="board", segment=seg_key)
        # ---- 载体 B：映射 ETF ----
        etf_out = simulate_vehicle(ctx, sel, vehicle="etf", segment=seg_key)

        base = {
            "segment": seg_label,
            "oos_label": "BURNED_OOS" if seg_label == "BURNED_OOS" else "",
            "fetched_at": fetched_at,
            "year": 2026,
        }
        for name, out in (("board", board_out), ("etf", etf_out)):
            m = out.get("metrics") or {}
            if not m:
                continue
            rows.append({
                **base, "vehicle": "板块指数" if name == "board" else "映射ETF",
                "vehicle_key": name, "role": "", "top_n": None,
                "ann_return": m.get("ann_return"),
                "excess_ann": m.get("excess_ann"),
                "gross_excess_ann": m.get("gross_excess_ann_000300"),
                "cost_drag_ann": m.get("cost_drag_ann"),
                "ann_turnover": m.get("ann_turnover"),
                "sharpe": m.get("sharpe"),
                "max_drawdown": m.get("max_drawdown"),
                "periods": m.get("periods"),
                "cash_slot_share": m.get("cash_slot_share"),
                "beats_equal": None, "random_p99_2": _board_random_p992(seg_label),
            })

        # ---- 载体 C：个股（角色 × N）+ 同池随机选股对照 ----
        pool_all = roles[(roles["trade_date"].isin(set(sel["rebalance_date"].astype(str))))
                         & (~roles["is_excluded"].fillna(False))]
        codes = sorted(pool_all["ts_code"].unique().tolist())
        lo, hi = ctx.dates[0], ctx.dates[-1]
        if seg_key == "IS":
            lo = str(sel["rebalance_date"].iloc[0])
            hi = str(sel["next_date"].iloc[-1])
        else:
            lo = str(sel["rebalance_date"].iloc[0])
            hi = str(sel["next_date"].iloc[-1])
        compiled = compile_panel(_load_market_panel(codes, lo, hi)) if codes else {}

        for role in ROLE_ORDER:
            for n in TOP_N_CHOICES:
                plan = build_stock_plan(sel, roles, role=role, top_n=n)
                out = simulate_stock_portfolio(
                    ctx, sel, roles, role=role, top_n=n, segment=seg_key,
                    compiled=compiled, plan=plan, pool=pool_all[pool_all[f"is_{role}"].fillna(False)],
                )
                m = out.get("metrics") or {}
                if not m:
                    continue
                rows.append({
                    **base, "vehicle": f"个股-{role}", "vehicle_key": f"stock_{role}",
                    "role": role, "top_n": n,
                    "ann_return": m.get("ann_return"),
                    "excess_ann": m.get("excess_ann"),
                    "gross_excess_ann": m.get("gross_excess_ann_000300"),
                    "cost_drag_ann": m.get("cost_drag_ann"),
                    "ann_turnover": m.get("ann_turnover"),
                    "sharpe": m.get("sharpe"),
                    "max_drawdown": m.get("max_drawdown"),
                    "periods": m.get("periods"),
                    "blocked_buy": m.get("blocked_buy_events"),
                    "blocked_sell": m.get("blocked_sell_events"),
                    "cash_slot_share": None,
                    "beats_equal": None, "random_p99_2": None,
                })
                for r in out.get("periods", []):
                    r.update({"segment": seg_label,
                              "oos_label": "BURNED_OOS" if seg_label == "BURNED_OOS" else "",
                              "fetched_at": fetched_at})
                periods_all.extend(out.get("periods", []))

        # 同池随机选股对照：不依赖角色，按 N 各跑 seeds 次
        for n in TOP_N_CHOICES:
            plan_rand = build_stock_plan(sel, roles, role="follow", top_n=n, random_pick=True)
            ex = []
            for s in range(seeds):
                o = simulate_stock_portfolio(
                    ctx, sel, roles, role="follow", top_n=n, segment=seg_key,
                    seed=s, random_pick=True, compiled=compiled, plan=plan_rand, pool=pool_all,
                )
                mm = o.get("metrics") or {}
                if mm.get("excess_ann") is not None:
                    ex.append(float(mm["excess_ann"]))
            arr = np.array(ex, dtype=float)
            if arr.size == 0:
                continue
            audit.setdefault("same_pool_random", []).append({
                "segment": seg_label, "top_n": n, "seeds": int(arr.size),
                "mean": round(float(arr.mean()), 5),
                "p95": round(float(np.percentile(arr, 95)), 5),
                "p99_2": round(float(np.percentile(arr, 99.2)), 5),
            })
            rows.append({
                **base, "vehicle": f"同池随机-{n}", "vehicle_key": "stock_random",
                "role": "random", "top_n": n,
                "ann_return": None,
                "excess_ann": round(float(arr.mean()), 5),
                "gross_excess_ann": None, "cost_drag_ann": None,
                "ann_turnover": None, "sharpe": None, "max_drawdown": None,
                "periods": int(arr.size),
                "cash_slot_share": None, "beats_equal": None,
                "random_p99_2": round(float(np.percentile(arr, 99.2)), 5),
            })

    cmp_df = pd.DataFrame(rows)
    if cmp_df.empty:
        return {"status": "no_rows"}

    # ---- 1b) 载体质量画像（Layer 3，前端直供）----
    quality: dict[str, Any] = {}
    if persist:
        try:
            from .vehicle_quality import build_vehicle_quality

            quality = build_vehicle_quality(calendar=ctx.dates, snapshot=roles, persist=True)
        except Exception as exc:  # noqa: BLE001 - 画像失败不应阻断主结论
            logger.warning("vehicle_quality failed: %s", exc)
            quality = {"status": "failed", "detail": str(exc)}
    else:
        quality = {"status": "skipped"}

    # ---- 2) 双层归因 ----
    attr = _attribution(cmp_df, audit)
    attr_df = pd.DataFrame(attr)

    # ---- 3) 执行约束审计 ----
    exec_audit = _exec_audit(ctx, periods_all, roles)

    if persist:
        replace_year_partition(cmp_df, "findings", COMPARE_DATASET,
                              pk=("segment", "vehicle_key", "role", "top_n"), source="p7.vehicles")
        if not attr_df.empty:
            replace_year_partition(attr_df, "findings", ATTR_DATASET,
                                   pk=("segment", "layer", "role", "top_n"), source="p7.attribution")
        if periods_all:
            pdf = pd.DataFrame(periods_all)
            pdf["year"] = pdf["next_date"].str[:4].astype(int)
            for _y, chunk in pdf.groupby("year"):
                upsert_year_partition(
                    chunk, "findings", "p7_stock_periods",
                    pk=("role", "top_n", "segment", "rebalance_date"), source="p7.vehicles",
                )
        if exec_audit.get("rows"):
            adf = pd.DataFrame(exec_audit["rows"])
            adf["year"] = 2026
            replace_year_partition(adf, "findings", AUDIT_DATASET,
                                   pk=("check", "segment", "detail"), source="p7.audit")

    return {
        "status": "ok",
        "roles_rows": int(len(roles)),
        "compare_rows": int(len(cmp_df)),
        "compare": cmp_df.to_dict("records"),
        "attribution": attr,
        "exec_audit": exec_audit,
        "same_pool_random": audit.get("same_pool_random", []),
        "quality": quality,
        "segments": [s for s, _ in SEGMENTS_P7],
        "seeds": seeds,
        "fetched_at": fetched_at,
    }


def _attribution(cmp_df: pd.DataFrame, audit: dict) -> list[dict]:
    """总超额 = 选板块贡献 + 板块内选股贡献（以板块指数为中间项，严格可加）。"""
    out: list[dict] = []
    for seg in cmp_df["segment"].unique():
        sub = cmp_df[cmp_df["segment"] == seg]
        board = sub[sub["vehicle_key"] == "board"]
        if board.empty:
            continue
        board_exc = float(board["excess_ann"].iloc[0] or 0)
        rnd = [r for r in audit.get("same_pool_random", []) if r["segment"] == seg]
        board_rnd_mean = _board_random_mean(seg)
        board_layer = board_exc - (board_rnd_mean or 0.0)

        out.append({
            "segment": seg, "layer": "选板块贡献", "role": "", "top_n": None,
            "value": round(board_layer, 5),
            "board_excess": round(board_exc, 5),
            "random_board_mean": board_rnd_mean,
            "note": "板块指数组合超额 − 同频随机选板块均值（P6 的 1000 种子对照）",
            "year": 2026,
        })

        for role in ROLE_ORDER:
            for n in TOP_N_CHOICES:
                row = sub[(sub["vehicle_key"] == f"stock_{role}") & (sub["top_n"] == n)]
                if row.empty:
                    continue
                stock_exc = float(row["excess_ann"].iloc[0] or 0)
                pick_layer = stock_exc - board_exc
                same_pool = next((r for r in rnd if r["top_n"] == n), None)
                out.append({
                    "segment": seg, "layer": "板块内选股贡献", "role": role, "top_n": n,
                    "value": round(pick_layer, 5),
                    "board_excess": round(board_exc, 5),
                    "random_board_mean": board_rnd_mean,
                    "stock_excess": round(stock_exc, 5),
                    "same_pool_random_mean": same_pool["mean"] if same_pool else None,
                    "same_pool_random_p99_2": same_pool["p99_2"] if same_pool else None,
                    "total_vs_random_board": round(stock_exc - (board_rnd_mean or 0.0), 5),
                    "note": "个股组合超额 − 板块指数超额；同池随机均值另列作对照",
                    "year": 2026,
                })
    return out


def _exec_audit(ctx: BtContext, periods: list[dict], roles: pd.DataFrame) -> dict[str, Any]:
    """执行约束审计：一字涨停禁买、跌停/停牌卖出顺延、被影响笔数占比。"""
    if not periods:
        return {"rows": [], "status": "no_periods"}
    pdf = pd.DataFrame(periods)
    rows: list[dict] = []
    for seg, sub in pdf.groupby("segment"):
        bb = int(sub["blocked_buy"].max() or 0) if "blocked_buy" in sub else 0
        bs = int(sub["blocked_sell"].max() or 0) if "blocked_sell" in sub else 0
        fills = int(sub["n_holdings"].sum()) if "n_holdings" in sub else 0
        rows.append({
            "check": "blocked_events", "segment": seg,
            "detail": "买入被挡(涨停/停牌) / 卖出被挡(跌停/停牌)",
            "value": f"{bb}/{bs}",
            "rate": round((bb + bs) / fills, 4) if fills else None,
            "note": "累计事件数；rate 为占持仓构建次数比例",
        })
    # 一字涨停反查：抽查被挡样本里 close>=up_limit 的真实占比
    lim = read_dataset("stock_limit", "normalized", date_col="trade_date")
    px = read_dataset("stock_daily", "normalized", date_col="trade_date")
    if not lim.empty and not px.empty:
        merged = px.merge(lim[["trade_date", "ts_code", "up_limit", "down_limit"]],
                          on=["trade_date", "ts_code"], how="inner")
        merged["close"] = pd.to_numeric(merged["close"], errors="coerce")
        merged = merged[merged["trade_date"] >= "2020-01-01"]
        hit_up = int((merged["close"] >= merged["up_limit"] - 1e-6).sum())
        hit_dn = int((merged["close"] <= merged["down_limit"] + 1e-6).sum())
        rows.append({
            "check": "limit_touch_pool", "segment": "全样本",
            "detail": "收盘触及涨停/跌停的股票-日数量（说明约束确有触发场景）",
            "value": f"{hit_up}/{hit_dn}",
            "rate": None, "note": "close >= up_limit 判涨停；close <= down_limit 判跌停",
        })
    return {"status": "ok", "rows": rows}
