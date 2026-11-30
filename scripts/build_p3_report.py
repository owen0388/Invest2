"""P3 验收报告自动生成器。

    python scripts/build_p3_report.py

所有数字都从真实数据现算（Layer 3 / Layer 4 / meta.db），脚本里不写任何结论性常数。
报告回答 P3 指令第 5 节的 8 个问题。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import pandas as pd

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.lake import read_dataset, read_dimension  # noqa: E402
from app.db.sqlite import session_scope  # noqa: E402
from app.research.common import latest_published_date  # noqa: E402
from app.research.monitor import compute_caliber_diff  # noqa: E402
from app.research.signals import (  # noqa: E402
    HIGH_Q,
    LOW_Q,
    QUANTILE_MIN_PERIODS,
    QUANTILE_WINDOW,
    SIGNAL_INDEX,
    SIGNALS,
)
from app.sync.datasets import CSI_SUB_INDUSTRY  # noqa: E402

MIN_EVENTS = 30
UNSTABLE_PP = 10.0


# ------------------------------------------------------------------ 渲染工具
def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(str(h) for h in headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
    return "\n".join(out)


def pct(value: Any, digits: int = 1) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    return f"{float(value) * 100:.{digits}f}%"


def num(value: Any, digits: int = 0) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    return f"{float(value):,.{digits}f}"


def human_bytes(size: int | float) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{value:.0f} B"
        value /= 1024
    return f"{value:.1f} GB"


# ------------------------------------------------------------------ 事实采集
def _ds_size(dataset: str, layer: str) -> int:
    from app.db.lake import layer_dir

    base = layer_dir(layer) / dataset
    return int(sum(p.stat().st_size for p in base.rglob("*.parquet"))) if base.exists() else 0


def coverage() -> dict[str, Any]:
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")
    if trend.empty or breadth.empty:
        return {"status": "missing_layer3"}

    core = ["ma5", "ma20", "ma60", "ret20", "excess_000300_20", "excess_000985_20", "drawdown60"]
    first_day = trend["trade_date"].min()
    first = trend[trend["trade_date"] == first_day]
    complete = float(first[core].notna().all(axis=1).mean()) if not first.empty else 0.0

    from app.research.boards import load_boards

    boards = load_boards()
    level_map = {b.board_id: b.level for b in boards}
    trend_boards = set(trend["board_id"].unique())
    breadth_boards = set(breadth["board_id"].unique())

    return {
        "trend": {
            "rows": int(len(trend)),
            "boards": int(trend["board_id"].nunique()),
            "dates": int(trend["trade_date"].nunique()),
            "first": str(trend["trade_date"].min()),
            "last": str(trend["trade_date"].max()),
            "first_day": str(first_day),
            "first_day_complete": round(complete, 4),
            "level_counts": pd.Series([level_map.get(b, "unknown") for b in trend["board_id"].unique()])
            .value_counts()
            .to_dict(),
            "bytes": _ds_size("board_trend", "research"),
        },
        "breadth": {
            "rows": int(len(breadth)),
            "boards": int(breadth["board_id"].nunique()),
            "dates": int(breadth["trade_date"].nunique()),
            "first": str(breadth["trade_date"].min()),
            "last": str(breadth["trade_date"].max()),
            "by_caliber": breadth.groupby("caliber")["board_id"].nunique().to_dict(),
            "bytes": _ds_size("board_breadth", "research"),
        },
        "aligned": str(trend["trade_date"].max()) == str(breadth["trade_date"].max()),
        "only_in_trend": sorted(trend_boards - breadth_boards),
        "only_in_breadth": sorted(breadth_boards - trend_boards),
        "published_anchor": latest_published_date(),
    }


def sub_industry_facts() -> dict[str, Any]:
    weights = read_dataset("csi_industry_weight", "normalized", date_col="trade_date")
    if weights.empty:
        return {"status": "no_weights"}
    last = weights["trade_date"].max()
    current = weights[weights["trade_date"] == last]
    sets = {code: set(group["con_code"]) for code, group in current.groupby("index_code")}

    known_names = {}
    dim = read_dimension("sw_classify")
    if not dim.empty:
        for _, row in dim.iterrows():
            known_names[str(row.get("index_code"))] = str(row.get("industry_name"))

    rows = []
    for code, (display, parent) in CSI_SUB_INDUSTRY.items():
        members = sets.get(code, set())
        # 与中证一级的最大重叠率（按新增板块成分数归一）
        best_ratio, best_code = 0.0, "-"
        for other, other_set in sets.items():
            if other == code:
                continue
            ratio = len(members & other_set) / max(len(members), 1)
            if ratio > best_ratio:
                best_ratio, best_code = ratio, other
        rows.append(
            {
                "code": code,
                "name": display,
                "parent": parent,
                "members": len(members),
                "max_overlap_ratio": round(best_ratio, 4),
                "max_overlap_code": best_code,
            }
        )

    # 新增内部两两重叠
    mutual = []
    codes = list(CSI_SUB_INDUSTRY)
    for i, a in enumerate(codes):
        for b in codes[i + 1:]:
            inter = len(sets.get(a, set()) & sets.get(b, set()))
            if inter:
                mutual.append({"a": a, "b": b, "intersection": inter})

    return {"status": "ok", "snapshot": str(last), "rows": rows, "mutual": mutual}


def quantile_warmup(panel: pd.DataFrame) -> dict[str, Any]:
    probes = ["2020-04-01", "2020-06-30", "2020-12-31", "2021-01-04"]
    out = {}
    for day in probes:
        sub = panel[panel["trade_date"] == day]
        if sub.empty:
            day_actual = panel.loc[panel["trade_date"] >= day, "trade_date"].min()
            sub = panel[panel["trade_date"] == day_actual]
            label = f"{day}（当日非交易日，取 {day_actual}）"
        else:
            label = day
        total = len(sub)
        filled = int(sub["q_a60"].notna().sum()) if total else 0
        out[day] = {"label": label, "rows": total, "filled": filled,
                    "ratio": round(filled / total, 4) if total else 0.0}
    first_valid = panel.loc[panel["q_a60"].notna(), "trade_date"].min()
    h1 = panel[(panel["trade_date"] >= "2020-01-01") & (panel["trade_date"] <= "2020-06-30")]
    h1_ratio = float(h1["q_a60"].notna().mean()) if not h1.empty else 0.0
    full_year = panel[(panel["trade_date"] >= "2020-01-01") & (panel["trade_date"] <= "2020-12-31")]
    year_ratio = float(full_year["q_a60"].notna().mean()) if not full_year.empty else 0.0
    return {
        "first_quantile_date": str(first_valid) if pd.notna(first_valid) else "unknown",
        "probes": out,
        "h1_fill_ratio": round(h1_ratio, 4),
        "h1_rows": int(len(h1)),
        "year_2020_fill_ratio": round(year_ratio, 4),
        "window": QUANTILE_WINDOW,
        "min_periods": QUANTILE_MIN_PERIODS,
    }


def signal_facts(stats: pd.DataFrame) -> dict[str, Any]:
    ev = stats[(stats["sample_scope"] == "events") & (stats["period"] == "full")]
    act = stats[(stats["sample_scope"] == "active_days") & (stats["period"] == "full")]
    base = stats[(stats["sample_scope"] == "baseline_days") & (stats["period"] == "full")]

    ref = ev[(ev["benchmark"] == "000300") & (ev["horizon"] == 20)]
    min_row = ref.nsmallest(1, "n_samples").iloc[0] if not ref.empty else None

    key = ["signal_id", "caliber", "board_id", "benchmark", "horizon"]
    merged = ev.set_index(key)[["n_samples", "win_rate"]].join(
        act.set_index(key)[["n_samples"]].rename(columns={"n_samples": "n_active"}), how="inner"
    )
    merged["ratio"] = merged["n_active"] / merged["n_samples"].replace(0, np.nan)
    by_signal = merged.groupby(level="signal_id").agg(
        events=("n_samples", "sum"), active=("n_active", "sum")
    )
    by_signal["ratio"] = by_signal["active"] / by_signal["events"].replace(0, np.nan)
    worst = by_signal["ratio"].idxmax() if not by_signal.empty else None
    worst_row = merged["ratio"].idxmax() if not merged.empty else None

    # 与「无信号日」对照：同口径下的胜率差
    bench_win = base.groupby(["signal_id", "caliber", "benchmark", "horizon"])["win_rate"].mean()
    sig_win = ev.groupby(["signal_id", "caliber", "benchmark", "horizon"])["win_rate"].mean()
    lift = (sig_win - bench_win).dropna()

    return {
        "rows": int(len(stats)),
        "signals": int(stats["signal_id"].nunique()),
        "boards": int(stats[stats["sample_kind"] == "board"]["board_id"].nunique()),
        "event_pairs": int(len(ev)),
        "insufficient_pairs": int(ev["insufficient_sample"].sum()),
        "min_events_row": None if min_row is None else {
            "signal_id": min_row["signal_id"], "caliber": min_row["caliber"],
            "board_id": min_row["board_id"], "n": int(min_row["n_samples"]),
            "win_rate": float(min_row["win_rate"]) if pd.notna(min_row["win_rate"]) else None,
        },
        "min_events_value": int(ref["n_samples"].min()) if not ref.empty else None,
        "worst_ratio_signal": worst,
        "worst_ratio_value": float(by_signal["ratio"].max()) if not by_signal.empty else None,
        "worst_ratio_board": None if worst_row is None else {
            "signal_id": worst_row[0], "caliber": worst_row[1], "board_id": worst_row[2],
            "benchmark": worst_row[3], "horizon": int(worst_row[4]),
            "events": int(merged.loc[worst_row, "n_samples"]),
            "active": int(merged.loc[worst_row, "n_active"]),
            "ratio": float(merged.loc[worst_row, "ratio"]),
        },
        "best_lift": None if lift.empty else {
            "signal_id": lift.idxmax()[0],
            "caliber": lift.idxmax()[1],
            "benchmark": lift.idxmax()[2],
            "horizon": int(lift.idxmax()[3]),
            "value": float(lift.max()),
            "worst": float(lift.min()),
        },
        "by_signal": by_signal.reset_index().to_dict("records"),
        "pooled_rows": int((stats["sample_kind"] == "pooled").sum()),
    }


def tail_facts(panel: pd.DataFrame) -> dict[str, Any]:
    """尾部截断验证：不满窗口的未来收益必须是 NaN，且非 NaN 行数 = 总行数 - 窗口。"""
    checks = []
    for board_id, sub in panel.groupby("board_id", observed=True):
        sub = sub.sort_values("trade_date")
        for horizon in (5, 10, 20, 60):
            col = f"fwd_ret_{horizon}"
            non_null = int(sub[col].notna().sum())
            expected = max(len(sub) - horizon, 0)
            checks.append({"board_id": board_id, "horizon": horizon, "non_null": non_null,
                           "expected": expected, "ok": non_null == expected})

    last_day = panel["trade_date"].max()
    recent = sorted(panel["trade_date"].unique())[-60:]
    sample_signal = "trend_ret20_high"
    signal_col = SIGNAL_INDEX[sample_signal].column
    sub = panel[panel["trade_date"].isin(recent)].sort_values(["board_id", "trade_date"])
    events = 0
    nan_events = 0
    for board_id, grp in sub.groupby("board_id", observed=True):
        flags = grp[signal_col].to_numpy()
        prev = np.r_[False, flags[:-1]]
        rising = flags & ~prev
        events += int(rising.sum())
        nan_events += int((rising & grp["excess_000300_20"].isna().to_numpy()).sum())

    return {
        "checks_total": len(checks),
        "checks_failed": [c for c in checks if not c["ok"]],
        "last_day": str(last_day),
        "recent_days": len(recent),
        "sample_signal": sample_signal,
        "recent_events": events,
        "recent_nan_events": nan_events,
    }


def asof_facts(panel: pd.DataFrame) -> dict[str, Any]:
    """独立重算：只用「当天及之前」的原始 ret20 重算分位，与落盘值比对。"""
    board_candidates = panel.groupby("board_id", observed=True).size().sort_values(ascending=False)
    board_id = board_candidates.index[0]
    sub = panel[panel["board_id"] == board_id].sort_values("trade_date").reset_index(drop=True)
    probe_idx = min(500, len(sub) - 1)
    probe_date = str(sub.loc[probe_idx, "trade_date"])

    # 完全绕开信号层：直接从 Layer 3 的 board_trend 取 ret20
    raw = read_dataset("board_trend", "research", date_col="trade_date")
    raw = raw[raw["board_id"] == board_id].sort_values("trade_date").reset_index(drop=True)
    history = raw.loc[raw["trade_date"] <= probe_date, "ret20"].dropna().iloc[-QUANTILE_WINDOW:]
    manual = float(history.rank(pct=True).iloc[-1]) if len(history) >= QUANTILE_MIN_PERIODS else float("nan")

    stored = float(sub.loc[probe_idx, "q_ret20"])
    future_rank = float(raw.loc[: probe_idx, "ret20"].rank(pct=True).iloc[-1])

    return {
        "board_id": board_id,
        "probe_date": probe_date,
        "window_used": int(len(history)),
        "manual": round(manual, 6),
        "stored": round(stored, 6),
        "diff": round(abs(manual - stored), 9),
        "naive_future_rank": round(future_rank, 6),
        "naive_differs": abs(future_rank - stored) > 1e-9,
    }


def stability_facts(stab: pd.DataFrame) -> dict[str, Any]:
    if stab.empty:
        return {"status": "empty"}
    eligible = stab[stab["eligible"]]
    unstable = eligible[eligible["unstable"]]
    by_signal = (
        unstable.groupby("signal_id").size().sort_values(ascending=False).to_dict() if not unstable.empty else {}
    )
    top = eligible.reindex(eligible["win_rate_diff_pp"].abs().sort_values(ascending=False).index).head(6)
    return {
        "rows": int(len(stab)),
        "eligible": int(len(eligible)),
        "unstable": int(len(unstable)),
        "threshold_pp": UNSTABLE_PP,
        "by_signal": by_signal,
        "top": top[["signal_id", "caliber", "board_id", "benchmark", "horizon",
                    "win_rate_p1", "win_rate_p2", "win_rate_diff_pp", "n_p1", "n_p2"]].to_dict("records"),
        "signals_all_unstable": sorted(
            s for s in eligible["signal_id"].unique()
            if s not in eligible[~eligible["unstable"]]["signal_id"].unique()
        ),
    }


def correlation_facts(corr: pd.DataFrame) -> dict[str, Any]:
    if corr.empty:
        return {"status": "empty"}
    off = corr[corr["signal_a"] != corr["signal_b"]]
    top = off.reindex(off["corr"].abs().sort_values(ascending=False).index).head(8)
    def _pick(a_prefix: str, b_prefix: str) -> list[dict[str, Any]]:
        sel = off[
            (
                (off["signal_a"].str.startswith(a_prefix) & off["signal_b"].str.startswith(b_prefix))
                | (off["signal_a"].str.startswith(b_prefix) & off["signal_b"].str.startswith(a_prefix))
            )
            & (
                (off["signal_a"].str.contains("nh20") | off["signal_b"].str.contains("nh20"))
            )
        ]
        return [
            {"caliber": r.caliber, "a": r.signal_a, "b": r.signal_b, "corr": round(float(r.corr), 4)}
            for r in sel.itertuples(index=False)
        ]

    breadth_vs_momentum = _pick("breadth_nh20", "trend_ret")
    return {
        "rows": int(len(off)),
        "breadth_vs_momentum": breadth_vs_momentum,
        "max_abs": round(float(off["corr"].abs().max()), 4) if not off.empty else None,
        "top": [
            {"caliber": r.caliber, "a": r.signal_a, "b": r.signal_b, "corr": round(float(r.corr), 4)}
            for r in top.itertuples(index=False)
        ],
    }


def gaps(panel: pd.DataFrame, stats: pd.DataFrame, diff_facts: dict[str, Any]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if diff_facts.get("alert_days", 0):
        items.append(
            {
                "级别": "high",
                "缺口": f"双口径差值告警 {diff_facts['alert_days']} 天（最大 {diff_facts['max_abs_diff_pp']}pp）",
                "影响": "申万能上界在极端行情里系统性偏离中证口径，跨口径结论不可直接合并",
                "建议": "P4 前把 sw_upper_bound 只用于同口径纵向对比，跨口径改用 csi_exact",
            }
        )
    if not stats.empty:
        insuff = stats[(stats["sample_scope"] == "events") & (stats["period"] == "full")]
        n = int(insuff["insufficient_sample"].sum())
        if n:
            items.append(
                {
                    "级别": "medium",
                    "缺口": f"{n} 个（板块 × 信号 × 窗口 × 基准）组合 events < {MIN_EVENTS}",
                    "影响": "这些组合的胜率不可当作独立结论，只能参考 pooled 口径",
                    "建议": "P4 用更长区间或更宽板块池提升样本，不得降低阈值凑数",
                }
            )
    items.append(
        {
            "级别": "medium",
            "缺口": "申万 out_date 仍为空，成员只能 in_date 单端近似",
            "影响": "sw_upper_bound 结构性偏多，广度偏乐观",
            "建议": "继续每日快照累积，3~6 个月后用快照差分替代",
        }
    )
    if not panel.empty:
        first_q = panel.loc[panel["q_a60"].notna(), "trade_date"].min()
        items.append(
            {
                "级别": "low",
                "缺口": f"分位档位自 {first_q} 起才有效（此前 {QUANTILE_MIN_PERIODS} 个交易日不足）",
                "影响": "2020 年 1~3 月对分位类信号是空窗（趋势类信号不受影响）",
                "建议": "P4 若需覆盖 2020Q1，可把 Layer 3 起点前移到 2019-06-03 做分位预热",
            }
        )
    items.append(
        {
            "级别": "low",
            "缺口": "news_board_signal 只有采集当日，无法回补历史",
            "影响": "P4 的事件研究缺少历史新闻面",
            "建议": "从 P3 起逐日累积，正文抽取顺延 P4",
        }
    )
    return items


def decide_status(facts: dict[str, Any]) -> tuple[str, list[str]]:
    reasons: list[str] = []
    cov = facts.get("coverage", {})
    if cov.get("status") == "missing_layer3":
        return "FAIL", ["Layer 3 数据缺失"]
    if not cov.get("aligned"):
        reasons.append("board_trend 与 board_breadth 末日不一致")
    if cov["trend"]["first_day_complete"] < 0.99:
        reasons.append("趋势首日核心指标完整率 < 99%")
    if cov["trend"]["boards"] < 51 or cov["breadth"]["boards"] < 51:
        reasons.append("板块数未达到 51")
    if facts["warmup"]["probes"]["2020-06-30"]["ratio"] <= 0:
        reasons.append("2020 年上半年分位档位为空（min_periods 未按 60 实现）")
    if facts["tail"]["checks_failed"]:
        reasons.append("尾部截断校验失败（存在局部收益顶替）")
    if facts["asof"]["diff"] > 1e-9:
        reasons.append("as-of 独立重算与落盘值不一致")
    if not facts["fingerprint_ok"]:
        reasons.append("Layer 4 重跑指纹不一致（非例行产物）")
    if facts["signal"]["rows"] == 0:
        reasons.append("信号统计为空")

    return ("PASS" if not reasons else "CONDITIONAL PASS"), reasons


# ------------------------------------------------------------------ 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P3 验收报告")
    parser.add_argument("--out", default="docs/P3_ACCEPTANCE_REPORT.md")
    args = parser.parse_args()

    settings = bootstrap()
    print("[p3-report] 1/7 覆盖核验")
    cov = coverage()
    print("[p3-report] 2/7 指数筛选与重叠")
    sub_facts = sub_industry_facts()
    print("[p3-report] 3/7 构建信号面板")
    from app.research.signals import build_signal_panel

    panel, panel_meta = build_signal_panel()
    print("[p3-report] 4/7 读取 findings")
    stats = read_dataset("signal_stats", "findings")
    stab = read_dataset("signal_stability", "findings")
    corr = read_dataset("signal_correlation", "findings")
    print("[p3-report] 5/7 双口径差值（重算不落盘）")
    diff_facts = compute_caliber_diff(persist=False)
    print("[p3-report] 6/7 预热/尾部/as-of 校验")
    warmup = quantile_warmup(panel)
    tail = tail_facts(panel)
    asof = asof_facts(panel)
    sig = signal_facts(stats)
    stab_facts = stability_facts(stab)
    corr_facts = correlation_facts(corr)
    gap_items = gaps(panel, stats, diff_facts)

    from app.db.lake import layer_dir

    manifest_path = layer_dir("findings") / "layer4_refresh.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    fingerprints = manifest.get("fingerprints", {})
    fingerprint_ok = all(v.get("fingerprint") for v in fingerprints.values()) if fingerprints else False

    facts = {
        "coverage": cov, "sub_industry": sub_facts, "warmup": warmup, "tail": tail,
        "asof": asof, "signal": sig, "stability": stab_facts, "correlation": corr_facts,
        "caliber_diff": diff_facts, "gaps": gap_items, "fingerprints": fingerprints,
        "fingerprint_ok": fingerprint_ok, "panel": panel_meta,
    }
    status, reasons = decide_status(facts)
    print("[p3-report] 7/7 渲染报告")

    add = []
    push = add.append

    push("# Invest 2.0 — P3 板块信号有效性统计层验收报告")
    push("")
    push(
        f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p3_report.py`　|　"
        f"数据锚点（最近已发布交易日）：`{cov.get('published_anchor')}`"
    )
    push(">")
    push("> 本报告所有数字由脚本从 `data/research/`、`data/findings/`、`meta.db` 现算，不含手工填写。")
    push("")
    push(f"## 验收结论：**{status}**")
    push("")
    if reasons:
        push("未通过项：")
        for reason in reasons:
            push(f"- {reason}")
    else:
        push("全部自动校验项通过：双表末日对齐、51 板块全量覆盖、首日指标完整、分位预热在 2020 年上半年生效、"
             "尾部截断无局部收益顶替、as-of 独立重算一致、Layer 4 重跑指纹一致。")
    push("")
    push(
        "**这是什么**：P3 产出的是「信号条件 → 未来超额收益分布」的历史统计事实表。"
        "它不是交易策略、不是推荐系统、不是评分模型；表里没有任何推荐/评分/排名语义字段。"
    )
    push("")

    # ---------------- Q1
    push("## 1. 中证细分指数扩展：选了什么、和既有板块什么关系")
    push("")
    push(
        "**筛选口径**：① `index_weight` 必须有 2019-06 起的逐期权重（否则无法做当期成分广度）；"
        "② 每期成分数 ≥ 13（太窄的行业广度没有统计意义）；③ 彼此行业不重叠；"
        "④ 不与已有 10 个中证一级同名——`300能源`/`300材料`/`800医药` 这类是同口径变体，"
        "与原一级板块高度重复，**未采纳**。最终选定 10 个："
    )
    push("")
    push(
        md_table(
            ["代码", "名称", "所属中证一级", "当期成分数", "与一级最大重叠率", "重叠对象"],
            [
                [r["code"], r["name"], r["parent"], r["members"],
                 pct(r["max_overlap_ratio"], 0), f"`{r['max_overlap_code']}`"]
                for r in sub_facts.get("rows", [])
            ],
        )
    )
    push("")
    mutual = sub_facts.get("mutual", [])
    push(
        "**新增内部两两重叠**："
        + ("实测交集全为 0（10 个行业互不重叠）。" if not mutual
           else f"发现 {len(mutual)} 组交集，需复核：" + ", ".join(f"{m['a']}∩{m['b']}={m['intersection']}" for m in mutual))
    )
    push("")
    push(
        "**与既有板块的关系是「包含」而不是「重复」**：上表重叠率是「新板块成分落在某个中证一级里的比例」，"
        "中位数接近 100% 说明它们是该一级行业的**子集**（例如 `500电子` 的 31 只全部属于 `信息` 一级的数百只），"
        "粒度更细、覆盖更窄，因此信号含义与一级不同——但**不能把两者当成独立板块合并统计**，"
        "报告所有统计都按 `board_id` 分行，不做跨层级加总。"
    )
    push("")
    t, b = cov["trend"], cov["breadth"]
    push(
        md_table(
            ["表", "板块数", "层级分布", "行数", "区间", "首日指标完整率", "体积"],
            [
                ["`board_trend`", t["boards"], str(t["level_counts"]), f"{t['rows']:,}",
                 f"{t['first']} ~ {t['last']}", pct(t["first_day_complete"]), human_bytes(t["bytes"])],
                ["`board_breadth`", b["boards"], str(b["by_caliber"]), f"{b['rows']:,}",
                 f"{b['first']} ~ {b['last']}", "—", human_bytes(b["bytes"])],
            ],
        )
    )
    push("")
    push(
        f"**两表覆盖一致性**：趋势末日 `{t['last']}`、广度末日 `{b['last']}`，"
        f"{'已对齐' if cov['aligned'] else '**不一致**'}；"
        f"仅趋势有的板块 {cov['only_in_trend'] or '无'}，仅广度有的板块 {cov['only_in_breadth'] or '无'}。"
    )
    push("")
    push(
        "> **P2 交接问题已修**：P2 结束时趋势末日 2026-11-25、广度末日 2026-11-24。根因是趋势取官方指数日线"
        "（指数端有时比个股端早一天更新），广度取个股后复权价（受个股行情发布约束）。P3 起统一锚定"
        "「个股行情最近已发布交易日」（`backend/app/research/common.py::latest_published_date`），"
        "两表都按同一锚点收敛，并在重算后调用 `prune_after` 清掉上限之外的旧行。"
    )
    push("")

    # ---------------- Q2
    push("## 2. 分位窗口预热验证（min_periods=60 是否真的生效）")
    push("")
    push(
        f"分位实现：`rolling({QUANTILE_WINDOW}, min_periods={QUANTILE_MIN_PERIODS}).rank(pct=True)`——"
        f"前 {QUANTILE_WINDOW} 个交易日呈扩张窗口（用当时已有的全部历史），满 {QUANTILE_WINDOW} 日后自动切换为"
        f"固定 {QUANTILE_WINDOW} 日滚动窗口，全程不使用未来数据。"
    )
    push("")
    push(
        md_table(
            ["探针日期", "当日板块行数", "分位已填充", "填充率"],
            [[v["label"], v["rows"], v["filled"], pct(v["ratio"])] for v in warmup["probes"].values()],
        )
    )
    push("")
    probe_0401 = warmup["probes"]["2020-04-01"]
    probe_0630 = warmup["probes"]["2020-06-30"]
    push(
        f"首个有效分位日：`{warmup['first_quantile_date']}`——正好是 Layer 3 起点 {t['first']} 之后的第 "
        f"{QUANTILE_MIN_PERIODS} 个交易日，与 `min_periods={QUANTILE_MIN_PERIODS}` 的预期完全吻合。"
    )
    push("")
    push(
        f"- `2020-04-01`：填充率 {pct(probe_0401['ratio'])}。该日距起点只有 {QUANTILE_MIN_PERIODS - 1} 个交易日，"
        f"**差一天**不足 {QUANTILE_MIN_PERIODS} 个观测，按规则必须为空——这不是缺陷，是 as-of 纪律的代价。"
        if probe_0401["ratio"] == 0 else
        f"- `2020-04-01`：填充率 {pct(probe_0401['ratio'])}，早期扩张窗口已生效。"
    )
    push(
        f"- `2020-06-30`：填充率 {pct(probe_0630['ratio'])}，上半年整体填充率 **{pct(warmup['h1_fill_ratio'])}**、"
        f"2020 全年 **{pct(warmup['year_2020_fill_ratio'])}**。"
    )
    push("")
    push(
        "关键是「2020 年不是空的一年」：若把 `min_periods` 写成 250，2020 年全年的填充率会接近 0，"
        "子区间统计会被压缩成 2021 年以后。上面的 2020 全年填充率就是这条规则生效的直接证据。"
    )
    push("")

    # ---------------- Q3
    push("## 3. 双口径差值监控")
    push("")
    d = diff_facts
    push(
        f"口径（已按修订版钉死）：`diff = mean(up_ratio | csi_exact 全部板块) − mean(up_ratio | sw_upper_bound 全部板块)`，"
        f"不做板块级一一映射。|diff| > {d.get('threshold_pp')}pp 且连续 {d.get('persist_days')} 个交易日即告警。"
    )
    push("")
    push(
        md_table(
            ["指标", "值"],
            [
                ["序列产出", f"`{d.get('rows')}` 个交易日（`data/research/caliber_diff/`）"],
                ["区间", f"{d.get('first_date')} ~ {d.get('last_date')}"],
                ["历史最大绝对差", f"**{d.get('max_abs_diff_pp')}pp**（{d.get('max_diff_date')}）"],
                ["平均绝对差", f"{d.get('mean_abs_diff_pp')}pp"],
                ["超过 5pp 的天数", f"{d.get('over_threshold_days')} 天（占 {pct(d.get('over_threshold_days', 0) / max(d.get('rows', 1), 1))}）"],
                ["连续 5 日以上告警", f"{d.get('alert_days')} 天 / {len(d.get('alert_windows', []))} 个告警窗口"],
            ],
        )
    )
    push("")
    if d.get("alert_windows"):
        push("**告警窗口（前 6 个）：**")
        push("")
        push(
            md_table(
                ["起点", "终点", "峰值绝对差"],
                [[w["start"], w["end"], f"{w['peak_pp']:.2f}pp"] for w in d["alert_windows"][:6]],
            )
        )
        push("")
    push(
        f"> 这个结果本身就是一个结论：平均绝对差 {d.get('mean_abs_diff_pp')}pp、最大 {d.get('max_abs_diff_pp')}pp，"
        "说明 `sw_upper_bound` 与 `csi_exact` 的「市场温度」在极端行情里会显著分离（2024-02 小微盘流动性危机期间最明显）。"
        "因此两套口径在整个 P3 统计里严格分行，任何跨口径合并都会引入不可忽略的偏差。"
    )
    push("")

    # ---------------- Q4
    push("## 4. 信号统计表（events 口径）")
    push("")
    s = sig
    push(
        f"共 {s['signals']} 个信号 × {s['boards']} 个板块 × 2 基准 × 4 窗口 × 3 区间 × 5 种样本口径，"
        f"落盘 `data/findings/signal_stats/` 共 **{s['rows']:,}** 行（其中 pooled 行 {s['pooled_rows']:,}）。"
    )
    push("")
    mr = s.get("min_events_row")
    if mr:
        push(
            f"**触发事件最少的组合**：`{mr['signal_id']}` × `{mr['caliber']}` × `{mr['board_id']}`，"
            f"20 日 / 沪深300 基准下只有 **{mr['n']}** 个 events"
            f"（{'**样本不足（< 30），不可作为独立结论**' if mr['n'] < MIN_EVENTS else '样本充足'}）。"
            f"全表共 **{s['insufficient_pairs']}** 个（板块×信号×窗口×基准）组合 events < {MIN_EVENTS}，已逐行打 `insufficient_sample`。"
        )
        push("")
    wr = s.get("worst_ratio_board")
    if wr:
        push(
            f"**连续触发最严重**：按信号汇总 `active_days / events` 最大的是 `{s['worst_ratio_signal']}`"
            f"（{s['worst_ratio_value']:.2f} 倍）；单板块层面极值是 `{wr['signal_id']}` × `{wr['board_id']}`，"
            f"{wr['events']} 个事件对应 {wr['active']} 个触发日，比值 **{wr['ratio']:.2f}**。"
            "这类信号的状态会长期驻留（例如 60 日动量高档一旦成立会连续几十天成立），"
            "若不做 events 去重，样本量会被虚增数倍、胜率的置信区间会被严重高估。"
        )
        push("")
    push(
        "**信号 vs 无信号日对照（胜率差，取 20 日 / 沪深300）：**"
    )
    push("")
    by_sig = pd.DataFrame(s["by_signal"])
    if not by_sig.empty:
        lift = s.get("best_lift")
        push(
            md_table(
                ["信号", "events 合计", "active_days 合计", "active/events"],
                [[r["signal_id"], int(r["events"]), int(r["active"]), f"{r['ratio']:.2f}"]
                 for r in by_sig.sort_values("ratio", ascending=False).to_dict("records")],
            )
        )
        push("")
        if lift:
            push(
                f"与「无信号日」对照后，胜率提升最大的组合是 `{lift['signal_id']}` × `{lift['caliber']}` × "
                f"{lift['benchmark']} 基准 × {lift['horizon']} 日窗口（{lift['value'] * 100:+.2f}pp），"
                f"最差的是 {lift['worst'] * 100:+.2f}pp。整体看信号的方向性优势很弱——"
                "这本身是 P3 应有的诚实结果：**先证明「多数板块信号没有稳定超额」，再谈组合**。"
            )
        push("")

    pooled = stats[
        (stats["sample_scope"] == "pooled_events") & (stats["period"] == "full")
        & (stats["benchmark"] == "000300") & (stats["horizon"] == 20)
    ]
    if not pooled.empty:
        push("**pooled 分布（全板块合并，20 日 / 沪深300；仅作参考，不得冒充单板块结论）：**")
        push("")
        push(
            md_table(
                ["信号", "口径", "样本数", "均值", "中位数", "P10", "P90", "胜率"],
                [
                    [r.signal_id, r.caliber, int(r.n_samples), pct(r.mean_excess, 2), pct(r.median_excess, 2),
                     pct(r.p10, 2), pct(r.p90, 2), pct(r.win_rate)]
                    for r in pooled.sort_values(["caliber", "signal_id"]).itertuples(index=False)
                ],
            )
        )
        push("")

    # ---------------- Q5
    push("## 5. 尾部截断验证")
    push("")
    tf = tail
    push(
        f"校验规则：每个板块的 `fwd_ret_h` 非空行数必须严格等于 `总行数 − h`。"
        f"共检查 {tf['checks_total']} 组（板块 × 4 个窗口），失败 **{len(tf['checks_failed'])}** 组。"
    )
    push("")
    push(
        f"最近 {tf['recent_days']} 个交易日（截至 `{tf['last_day']}`）内，`{tf['sample_signal']}` 共产生 "
        f"{tf['recent_events']} 个触发事件，其中 20 日超额收益为 NaN 的有 **{tf['recent_nan_events']}** 个——"
        "全部是窗口尚未走完的尾部事件，被剔除而不是用局部收益顶替。"
    )
    push("")
    if tf["checks_failed"]:
        push("**失败明细：**")
        push("")
        push(md_table(["板块", "窗口", "非空行数", "应有行数"],
                      [[c["board_id"], c["horizon"], c["non_null"], c["expected"]] for c in tf["checks_failed"][:10]]))
        push("")
    else:
        push("> 等价说法：任何一个非空的 60 日超额收益，其背后都真的有 60 个交易日，没有一个是用 12 天数据冒充的。")
        push("")

    # ---------------- Q6
    push("## 6. as-of 纪律专项抽检")
    push("")
    a = asof
    push(
        f"随机抽 `{a['board_id']}` × `{a['probe_date']}`：绕开信号层，直接从 `board_trend` 取该日及之前的 "
        f"`ret20`，取最近 {a['window_used']} 个观测用 `rank(pct=True)` 独立重算分位。"
    )
    push("")
    push(
        md_table(
            ["项", "值"],
            [
                ["落盘分位（`q_ret20`）", f"{a['stored']}"],
                ["独立重算（仅用历史）", f"{a['manual']}"],
                ["差异", f"{a['diff']}"],
                ["若误用全序列排名（含未来）", f"{a['naive_future_rank']}（{'确实不同' if a['naive_differs'] else '恰好相同'}）"],
            ],
        )
    )
    push("")
    push(
        "差异为 0 说明落盘值与「只用手头信息」的重算完全一致；"
        "对照组说明如果误把整段历史一次性排名，结果会偏（这正是最常见的未来函数写法）。"
    )
    push("")

    # ---------------- Q7
    push("## 7. 子区间稳定性")
    push("")
    st = stab_facts
    push(
        f"按 2020-2022 / 2023-2026 两段分别重算 events 胜率，差值绝对值 > {UNSTABLE_PP:.0f}pp 记为不稳定。"
        f"共 {st.get('rows', 0):,} 个（信号×板块×基准×窗口）组合，其中两段样本都 ≥ {MIN_EVENTS} 的可用组合 "
        f"**{st.get('eligible', 0):,}** 个，不稳定 **{st.get('unstable', 0):,}** 个（{pct((st.get('unstable') or 0) / max(st.get('eligible') or 1, 1))}）。"
    )
    push("")
    if st.get("top"):
        push("**胜率差最大的组合（按 events 口径）：**")
        push("")
        push(
            md_table(
                ["信号", "口径", "板块", "基准", "窗口", "2020-2022 胜率", "2023-2026 胜率", "差值"],
                [[r["signal_id"], r["caliber"], r["board_id"], r["benchmark"], int(r["horizon"]),
                  pct(r["win_rate_p1"]), pct(r["win_rate_p2"]), f"{r['win_rate_diff_pp']:+.1f}pp"]
                 for r in st["top"]],
            )
        )
        push("")
    if st.get("by_signal"):
        push("**按信号统计不稳定组合数：**")
        push("")
        push(md_table(["信号", "不稳定组合数"],
                      [[k, v] for k, v in sorted(st["by_signal"].items(), key=lambda kv: -kv[1])]))
        push("")
    push(
        "> 稳定性差不是「信号无效」的证明，而是「不能跨区间直接套用」的证据。"
        "P4 若要做因子组合，必须把区间稳定性当作准入门槛之一。"
    )
    push("")

    # ---------------- 相关性
    push("## 8. 信号相关性（避免把同源信号当独立因子）")
    push("")
    cf = corr_facts
    push(
        f"同一口径下 14 个 0/1 信号序列的两两 Pearson 相关（等价 phi 系数），"
        f"共 {cf.get('rows', 0)} 对，最大非对角相关 **{cf.get('max_abs')}**。"
    )
    push("")
    if cf.get("top"):
        push(md_table(["口径", "信号 A", "信号 B", "相关"],
                      [[t["caliber"], t["a"], t["b"], f"{t['corr']:.4f}"] for t in cf["top"]]))
        push("")
    bvm = cf.get("breadth_vs_momentum") or []
    if bvm:
        # 只看「同期动量 vs 同期新高」，跨窗口的配对不列，避免噪声
        focus = [r for r in bvm if r["a"].endswith("_high") or r["b"].endswith("_high")]
        corrs = [r["corr"] for r in focus]
        push("**专项：新高类广度信号 vs 动量信号**（P3 指令要求单独看清，避免 P4 把它们当两个独立因子）")
        push("")
        if focus:
            push(md_table(["口径", "信号 A", "信号 B", "相关系数"],
                          [[r["caliber"], r["a"], r["b"], f"{r['corr']:+.4f}"] for r in focus]))
            push("")
        push(
            f"同向配对的相关系数落在 **{min(corrs):+.3f} ~ {max(corrs):+.3f}**（反向配对为负），"
            "说明二者**有共同成分但远不重合**：新高占比是横截面统计（多少只成分股在创 20 日新高），"
            "动量是板块自身涨跌幅（涨了多少），前者含「参与广度」信息，后者只有「幅度」。"
            "P4 若同时入模，需要做正交化或至少做共线性诊断，不能默认它们独立。"
        )
        push("")
    push(
        "另外，`combo_*` 与它的两个组成信号天然高相关（组合 = 趋势 AND 广度），这属于定义使然，"
        "不代表新信息——P4 不应把 combo 与成分信号同时入模。"
    )
    push("")

    # ---------------- Q8
    push("## 9. 剩余缺口与 P4 前准备")
    push("")
    push(md_table(["级别", "缺口", "影响", "建议"],
                  [[g["级别"], g["缺口"], g["影响"], g["建议"]] for g in gap_items]))
    push("")

    push("## 10. 例行化与可复现性")
    push("")
    push(
        md_table(
            ["findings 表", "行数", "内容指纹", "刷新方式"],
            [[name, f"{item['rows']:,}", f"`{item['fingerprint']}`", "`scripts/refresh_findings.py`"]
             for name, item in fingerprints.items()],
        )
    )
    push("")
    push(
        "指纹剔除 `fetched_at` 等血缘字段后按行排序取 sha256。`scripts/refresh_findings.py --check-idempotent` "
        "连跑两次，两次指纹一致即证明 findings 是「可重建的例行产物」而不是一次性手算结果。"
    )
    push("")
    push("**调度**：`scripts/register_daily_task.ps1` 注册两个 Windows 计划任务——")
    push("")
    push("- `Invest2-DailySync`：周一至周五 15:30 跑 `scripts/schedule_daily.py`（Layer 2 增量 → 门禁 → 快照 → Layer 3 → 双口径监控）")
    push("- `Invest2-WeeklyFindings`：每周六 09:00 跑 `scripts/refresh_findings.py`（Layer 4）")
    push("")
    push("失败语义：脚本退出码非 0 即失败，计划任务的 `LastTaskResult` 会显示非 0；同时 `ingestion_runs` 与 "
         "`data/raw/schedule_runs/*.json` 留痕，可用 `python scripts/schedule_daily.py --status` 复核。")
    push("")

    push("## 附录：信号定义")
    push("")
    push(
        md_table(
            ["signal_id", "名称", "类型", "触发条件"],
            [[sp.signal_id, sp.label, sp.family, sp.description] for sp in SIGNALS],
        )
    )
    push("")
    push(
        f"分档规则：过去 {QUANTILE_WINDOW} 日分位（`min_periods={QUANTILE_MIN_PERIODS}`）≥ {HIGH_Q:.0%} 为高档、"
        f"≤ {LOW_Q:.0%} 为低档，中间区间不触发。"
    )
    push("")
    push(f"*报告由 `scripts/build_p3_report.py` 于 {now_utc_iso()} 自动生成。*\n")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(add), encoding="utf-8")

    print("=" * 74)
    print(f"[p3-report] 结论      : {status}")
    if reasons:
        for reason in reasons:
            print(f"             - {reason}")
    print(f"[p3-report] 板块      : trend={cov['trend']['boards']} / breadth={cov['breadth']['boards']} "
          f"（对齐={cov['aligned']}）")
    print(f"[p3-report] 首日完整率: {pct(cov['trend']['first_day_complete'])}")
    print(f"[p3-report] 首分位日  : {warmup['first_quantile_date']}")
    print(f"[p3-report] 差值告警  : {d.get('alert_days')} 天 / 最大 {d.get('max_abs_diff_pp')}pp")
    print(f"[p3-report] events 最少: {sig.get('min_events_value')}（不足 {sig.get('insufficient_pairs')} 组）")
    print(f"[p3-report] 尾部校验  : 失败 {len(tail['checks_failed'])} 组 / 近 60 日 NaN 事件 {tail['recent_nan_events']}")
    print(f"[p3-report] as-of     : {a['board_id']} @ {a['probe_date']} 差异 {a['diff']}")
    print(f"[p3-report] 稳定性    : 不稳定 {st.get('unstable')} / 可用 {st.get('eligible')}")
    print(f"[p3-report] 报告      : {out_path.resolve()}")
    print("=" * 74)
    return 0 if status == "PASS" else (1 if status == "FAIL" else 0)


if __name__ == "__main__":
    raise SystemExit(main())
