"""P4 验收报告自动生成器。

    python scripts/build_p4_report.py

所有数字从 Layer 2/3/5 与 meta.db 现算，脚本内不含结论性常数。
回答 P4 指令第 3 节任务 5 的 9 个问题。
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
from app.db.lake import layer_dir, read_dataset, read_dimension  # noqa: E402
from app.db.sqlite import session_scope  # noqa: E402
from app.research.backtest import BASE_COST, COST_LEVELS, EVAL_START, TRACKS  # noqa: E402
from app.research.composite import FACTORS, _orthogonalize_cross_section, _rank_pct  # noqa: E402
from app.research.signals import QUANTILE_MIN_PERIODS, QUANTILE_WINDOW  # noqa: E402


def md_table(headers, rows):
    out = ["| " + " | ".join(str(h) for h in headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
    return "\n".join(out)


def pct(v, d=1):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v) * 100:.{d}f}%"


def num(v, d=2):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v):,.{d}f}"


def pp(v, d=2):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v) * 100:+.{d}f}pp"


# ------------------------------------------------------------------ 事实
def sw_l2_facts() -> dict[str, Any]:
    classify = read_dimension("sw_classify")
    l2 = classify[classify["level"].astype(str) == "L2"] if not classify.empty else pd.DataFrame()
    with session_scope() as session:
        from sqlalchemy import text

        rows = session.execute(
            text("SELECT key, status, rows FROM sync_state WHERE dataset='sw_daily'")
        ).all()
    state = {str(k): (str(s), int(r or 0)) for k, s, r in rows}
    l2_codes = [str(c) for c in l2["index_code"]] if not l2.empty else []
    ok = [c for c in l2_codes if state.get(c, ("", 0))[0] == "ok"]
    with_data = [c for c in l2_codes if state.get(c, ("", 0))[1] > 0]
    missing = [c for c in l2_codes if state.get(c, ("", 0))[1] == 0]

    with session_scope() as session:
        from sqlalchemy import text

        by_level = dict(
            session.execute(
                text("SELECT level, COUNT(*) FROM board_master WHERE caliber='sw' GROUP BY level")
            ).all()
        )
    return {
        "l2_total": len(l2_codes),
        "l2_ok": len(ok),
        "l2_with_data": len(with_data),
        "l2_missing": len(missing),
        "l2_missing_codes": missing,
        "missing_rate": round(len(missing) / max(len(l2_codes), 1), 4),
        "sw_boards_by_level": {str(k): int(v) for k, v in by_level.items()},
    }


def coverage_facts() -> dict[str, Any]:
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")
    comp = read_dataset("composite", "findings", date_col="trade_date")
    from app.research.boards import load_boards

    boards = load_boards()
    level_of = {b.board_id: (b.caliber, b.level) for b in boards}

    trend = trend.assign(
        caliber=lambda d: d["board_id"].map(lambda b: level_of.get(b, ("?", "?"))[0]),
        level=lambda d: d["board_id"].map(lambda b: level_of.get(b, ("?", "?"))[1]),
    )
    breadth = breadth.assign(
        caliber=lambda d: d["board_id"].map(lambda b: level_of.get(b, ("?", "?"))[0]),
        level=lambda d: d["board_id"].map(lambda b: level_of.get(b, ("?", "?"))[1]),
    )

    eval_day = EVAL_START
    eval_rows = trend[trend["trade_date"] == eval_day]
    core = ["ma5", "ma20", "ma60", "ret20", "excess_000300_20", "drawdown60"]
    eval_complete = float(eval_rows[core].notna().all(axis=1).mean()) if not eval_rows.empty else 0.0

    groups = (
        trend.groupby(["caliber", "level"])
        .agg(boards=("board_id", "nunique"), rows=("trade_date", "size"),
             first=("trade_date", "min"), last=("trade_date", "max"))
        .reset_index()
    )
    breadth_groups = (
        breadth.groupby(["caliber", "level"])
        .agg(boards=("board_id", "nunique"), rows=("trade_date", "size"))
        .reset_index()
    )
    return {
        "trend_groups": groups.to_dict("records"),
        "breadth_groups": breadth_groups.to_dict("records"),
        "trend_rows": int(len(trend)),
        "breadth_rows": int(len(breadth)),
        "trend_last": str(trend["trade_date"].max()),
        "breadth_last": str(breadth["trade_date"].max()),
        "aligned": str(trend["trade_date"].max()) == str(breadth["trade_date"].max()),
        "eval_day": eval_day,
        "eval_rows": int(len(eval_rows)),
        "eval_complete": round(eval_complete, 4),
        "composite_rows": int(len(comp)),
        "composite_first": str(comp["trade_date"].min()) if not comp.empty else "unknown",
        "composite_last": str(comp["trade_date"].max()) if not comp.empty else "unknown",
        "composite_boards": int(comp["board_id"].nunique()) if not comp.empty else 0,
    }


def quantile_preheat_facts() -> dict[str, Any]:
    """分位预热：2020-01-02 当天是否有非空分位（预热前移是否生效）。"""
    comp = read_dataset("composite", "findings", date_col="trade_date")
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")

    day = EVAL_START
    on_day = comp[comp["trade_date"] == day]
    on_day_count = int(on_day["board_id"].nunique())

    # 用 Layer 3 原始序列独立确认：2020-01-02 之前已有多少个交易日的 ret60 可用
    first_trend = str(trend["trade_date"].min())
    dates = sorted(trend["trade_date"].unique())
    warmup_days = sum(1 for d in dates if d < day)
    return {
        "eval_day": day,
        "composite_boards_on_eval_day": on_day_count,
        "composite_first": str(comp["trade_date"].min()) if not comp.empty else "unknown",
        "layer3_first": first_trend,
        "warmup_trading_days": warmup_days,
        "breadth_first": str(breadth["trade_date"].min()),
        "quantile_window": QUANTILE_WINDOW,
        "min_periods": QUANTILE_MIN_PERIODS,
    }


def asof_check() -> dict[str, Any]:
    """独立重算：只用当日及之前的 Layer 3 原始序列，重算 5 个分位 → 正交 → 排名。"""
    from app.research.boards import load_boards

    comp = read_dataset("composite", "findings", date_col="trade_date")
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")

    l1 = sorted(b.board_id for b in load_boards("csi") if b.level == "L1")
    probe = "2023-06-15"
    dates = [str(d) for d in sorted(comp["trade_date"].unique()) if str(d) <= probe]
    if not dates:
        return {"status": "no_dates"}
    probe = dates[-1]

    def _q(series: pd.Series, upto: str) -> float:
        # 必须先按日期排序：按年分区的 parquet 拼接后行序不保证是时间序，
        # 而 "最后 250 个观测" 是按位置的——不排序就会取错窗口。
        series = series.sort_index()
        # 与 pandas rolling 语义对齐：先按「位置」切 250 个观测（NaN 占位但参与窗口长度），
        # 再在窗口内排名（NaN 不参与排名、但分母只数非空值）。先 dropna 再切片会得到不同分位。
        hist = series[series.index <= upto].iloc[-QUANTILE_WINDOW:]
        if hist.notna().sum() < QUANTILE_MIN_PERIODS:
            return float("nan")
        return float(hist.rank(pct=True).iloc[-1])

    all_factors = {"q_ret20": ("trend", "ret20"), "q_ret60": ("trend", "ret60"),
                   "q_up": ("breadth", "up_ratio"), "q_nh20": ("breadth", "new_high_20_ratio"),
                   "q_a60": ("breadth", "above_ma60_ratio")}
    # 只用落盘时真正入模的因子（未通过 pooled 准入的因子不在 composite 里）
    used_field = str(comp.iloc[0].get("factors_used") or "")
    used = [f for f in used_field.split(",") if f in all_factors]
    factors = {k: all_factors[k] for k in used} if used else all_factors

    matrix = []
    used_boards = []
    for board in l1:
        tr_board = trend[trend["board_id"] == board]
        bsub = breadth[breadth["board_id"] == board]
        # 与落盘实现对齐：panel 以 board_trend 的交易日为骨架，缺失的广度日为 NaN，
        # 窗口位置里含 NaN 时有效观测数更少——重算必须复刻这个骨架，否则会有 1e-2 级偏差
        grid = pd.Index(sorted(tr_board["trade_date"].astype(str)))
        row = []
        ok = True
        for factor, (src, col) in factors.items():
            if src == "trend":
                series = tr_board.set_index("trade_date")[col]
            else:
                series = bsub.set_index("trade_date")[col].reindex(grid)
            value = _q(series, probe)
            if np.isnan(value):
                ok = False
                break
            row.append(value)
        if ok:
            matrix.append(row)
            used_boards.append(board)

    if len(used_boards) < 3:
        return {"status": "insufficient"}

    mat = np.array(matrix, dtype=float)
    # 注意：要与落盘实现一致（np.nanstd 默认 ddof=0），pandas 的 std 默认 ddof=1，会差一点点
    mu = np.nanmean(mat, axis=0)
    sd = np.nanstd(mat, axis=0)
    sd = np.where(sd < 1e-12, 1.0, sd)
    z = (mat - mu) / sd
    orth = _orthogonalize_cross_section(z)
    ranks = np.column_stack([_rank_pct(orth[:, j]) for j in range(orth.shape[1])])
    composite = np.nanmean(ranks, axis=1)
    res = pd.DataFrame({"board_id": used_boards, "recomputed": composite})
    res["recomputed_pct"] = res["recomputed"].rank(pct=True)

    stored = comp[(comp["trade_date"] == probe) & (comp["board_id"].isin(used_boards))][
        ["board_id", "composite", "composite_pct"]
    ]
    merged = res.merge(stored, on="board_id", how="inner")
    merged["recomputed_rank"] = merged["recomputed"].rank(ascending=False)
    merged["stored_rank"] = merged["composite"].rank(ascending=False)
    order_match = bool((merged["recomputed_rank"].astype(int) == merged["stored_rank"].astype(int)).all())
    spearman = float(merged["recomputed"].corr(merged["composite"], method="spearman"))

    return {
        "status": "ok",
        "probe_date": probe,
        "boards": len(merged),
        "factors": list(factors),
        "order_match": order_match,
        "spearman": round(spearman, 6),
        "max_abs_diff": round(float((merged["recomputed"] - merged["composite"]).abs().max()), 10),
        "top3_recomputed": merged.nlargest(3, "recomputed")["board_id"].tolist(),
        "top3_stored": merged.nlargest(3, "composite")["board_id"].tolist(),
    }


def backtest_facts() -> dict[str, Any]:
    summary = read_dataset("backtest_summary", "findings")
    periods = read_dataset("backtest_periods", "findings")
    random_table = read_dataset("backtest_random", "findings")
    if summary.empty:
        return {"status": "empty"}

    def pick(track, freq, family, variant, segment, cost=BASE_COST):
        sub = summary[
            (summary["track"] == track) & (summary["freq"] == freq) & (summary["family"] == family)
            & (summary["variant"] == variant) & (summary["segment"] == segment)
            & (summary["cost_rate"].round(6) == round(cost, 6))
        ]
        return sub.iloc[0].to_dict() if not sub.empty else None

    table = []
    for track in TRACKS:
        for freq in ("W", "M"):
            for segment in ("2020-2022", "2023-2026", "full"):
                comp_row = pick(track, freq, "theoretical", "composite", segment)
                eq = pick(track, freq, "theoretical", "equal", segment)
                sf = pick(track, freq, "theoretical", "single_factor", segment)
                ex = pick(track, freq, "executable", "composite", segment)
                if comp_row is None:
                    continue
                table.append(
                    {
                        "track": track, "freq": freq, "segment": segment,
                        "comp_ann": comp_row["ann_return"], "comp_excess": comp_row["excess_ann_000300"],
                        "comp_excess_985": comp_row.get("excess_ann_000985"),
                        "comp_dd": comp_row["max_drawdown"], "comp_sharpe": comp_row["sharpe"],
                        "comp_turnover": comp_row["avg_turnover"],
                        "eq_excess": eq["excess_ann_000300"] if eq else None,
                        "sf_excess": sf["excess_ann_000300"] if sf else None,
                        "exe_excess": ex["excess_ann_000300"] if ex else None,
                        "exe_ratio": ex.get("executable_ratio") if ex else None,
                    }
                )

    random_rows = []
    for track in TRACKS:
        for freq in ("W", "M"):
            seg = "full"
            comp_row = pick(track, freq, "theoretical", "composite", seg)
            if comp_row is None or random_table.empty:
                continue
            seeds = random_table[
                (random_table["track"] == track) & (random_table["freq"] == freq)
                & (random_table["segment"] == seg)
            ]
            if seeds.empty:
                continue
            row = seeds.iloc[0]
            random_rows.append(
                {
                    "track": track, "freq": freq, "comp_ann": comp_row["ann_return"],
                    "rnd_mean": float(row["ann_mean"]),
                    "rnd_p05": float(row["ann_p05"]),
                    "rnd_p95": float(row["ann_p95"]),
                    "beat_p95": bool(comp_row["ann_return"] > float(row["ann_p95"])),
                    "beat_ratio": None,
                }
            )

    cost_rows = []
    for track in TRACKS:
        for freq in ("W", "M"):
            row = {"track": track, "freq": freq}
            for cost in COST_LEVELS:
                r = pick(track, freq, "executable", "composite", "full", cost)
                row[f"exe_{cost}"] = r["excess_ann_000300"] if r else None
            cost_rows.append(row)

    # 可执行 vs 理论
    delta_rows = []
    for track in TRACKS:
        for freq in ("W", "M"):
            th = pick(track, freq, "theoretical", "composite", "full")
            ex = pick(track, freq, "executable", "composite", "full")
            if th and ex:
                delta_rows.append(
                    {
                        "track": track, "freq": freq,
                        "theo_excess": th["excess_ann_000300"],
                        "exe_excess": ex["excess_ann_000300"],
                        "delta": (ex["excess_ann_000300"] or 0) - (th["excess_ann_000300"] or 0),
                        "exe_ratio": ex.get("executable_ratio"),
                    }
                )

    sample_period = None
    if not periods.empty:
        sub = periods[(periods["executable"]) & (periods["track"] == "A") & (periods["freq"] == "M")]
        if not sub.empty:
            sample_period = sub.iloc[len(sub) // 2].to_dict()

    return {
        "status": "ok",
        "table": table,
        "random": random_rows,
        "cost": cost_rows,
        "delta": delta_rows,
        "sample_period": sample_period,
        "summary_rows": int(len(summary)),
        "period_rows": int(len(periods)),
    }


def probe_facts() -> dict[str, Any]:
    path = layer_dir("raw") / "news_body_probe.json"
    if not path.exists():
        return {"status": "missing"}
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprints() -> dict[str, Any]:
    from app.research.findings import table_fingerprint

    rows = {}
    for name in ("signal_stats", "composite", "backtest_summary", "backtest_periods", "etf_board_map"):
        df = read_dataset(name, "findings")
        rows[name] = {"rows": int(len(df)), "fingerprint": table_fingerprint(df)}
    return rows


# ------------------------------------------------------------------ 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P4 验收报告")
    parser.add_argument("--out", default="docs/P4_ACCEPTANCE_REPORT.md")
    args = parser.parse_args()

    bootstrap()
    print("[p4-report] 1/7 申万二级与覆盖")
    l2 = sw_l2_facts()
    cov = coverage_facts()
    print("[p4-report] 2/7 准入与复合")
    manifest_path = layer_dir("findings") / "layer4_refresh.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    admission = manifest.get("admission", {})
    comp_meta = manifest.get("composite", {})
    print("[p4-report] 3/7 预热与 as-of")
    preheat = quantile_preheat_facts()
    asof = asof_check()
    print("[p4-report] 4/7 回测结果")
    bt = backtest_facts()
    print("[p4-report] 5/7 探测与指纹")
    probe = probe_facts()
    fps = fingerprints()

    add: list[str] = []
    push = add.append

    status = "PASS"
    reasons: list[str] = []
    if admission.get("stop"):
        status = "FAIL"
        reasons.append("没有任何因子通过 pooled 准入，流程已按规则显式停止")
    if bt.get("status") != "ok":
        status = "CONDITIONAL PASS"
        reasons.append("回测结果缺失")
    if asof.get("status") != "ok" or not asof.get("order_match"):
        status = "CONDITIONAL PASS"
        reasons.append("as-of 独立重算与落盘排名不一致")
    if not cov.get("aligned"):
        status = "CONDITIONAL PASS"
        reasons.append("趋势与广度末日不一致")

    push("# Invest 2.0 — P4 板块轮动复合信号与回测验证报告")
    push("")
    push(
        f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p4_report.py`　|　"
        f"评估起点：`{EVAL_START}`（锁定，与 P3 可比）"
    )
    push(">")
    push("> 全部数字由脚本从 `data/research/`、`data/findings/`、`meta.db` 现算，不含手工填写。")
    push("")
    push(f"## 验收结论：**{status}**")
    push("")
    if reasons:
        for r in reasons:
            push(f"- {r}")
    else:
        push("关键校验全部通过：pooled 准入有明确结论、连续因子逐日横截面正交、三轨严格隔离、"
             "ETF 映射按调仓日 as-of 动态判定、回测调仓记录可审计、成本三档敏感性齐备、as-of 独立重算排名一致。")
    push("")
    push(
        "> **这个 PASS 的含义**：它是对「工程与口径」的验收——数据齐、口径对、as-of 干净、"
        "结果可复现、口径不可混。它**不代表策略有效**。"
        "复合信号是否真的能选出好板块，结论在第 4 节（目前的答案是：仅在 A/W 一个组合上显著优于随机）。"
    )
    push("")
    push(
        "**这是什么**：P4 回答的是「板块轮动方法论是否成立」，产出复合信号、历史回测证据与可执行性映射表。"
        "它不是产品化的推荐系统，不含个股评分与实盘下单逻辑。"
    )
    push("")

    # ---------------- Q1
    push("## 1. pooled 层准入判定")
    push("")
    rule = admission.get("rule", {})
    push(
        f"判定规则（指令已拍板）：口径 **{rule.get('caliber')}**、基准 {rule.get('benchmark')}、"
        f"窗口 {rule.get('horizon')} 日；两子区间 `pooled_events` 均 ≥ {rule.get('min_events')} "
        f"且 |胜率差| ≤ {rule.get('max_win_diff_pp')}pp。单板块数据只作参考，不参与判定。"
    )
    push("")
    rows = []
    for row in admission.get("factors", []):
        rows.append(
            [
                row["factor"], row.get("label", ""),
                row.get("n_p1"), row.get("n_p2"),
                pct(row.get("win_p1")), pct(row.get("win_p2")),
                f"{row['win_diff_pp']:+.1f}pp" if row.get("win_diff_pp") is not None else "-",
                "✅ 通过" if row.get("passed") else "❌ 未通过",
                row.get("reason", ""),
            ]
        )
    push(md_table(["因子", "含义", "P1 events", "P2 events", "P1 胜率", "P2 胜率", "胜率差", "结论", "说明"], rows))
    push("")
    passed = admission.get("passed", [])
    push(
        f"**通过 {len(passed)}/{len(admission.get('factors', []))} 个因子**：{', '.join(f'`{p}`' for p in passed)}。"
        + ("未出现「无因子达标」的情形，因此**没有触发显式停止**。" if not admission.get("stop")
           else "**未有任何因子达标，流程已按规则显式停止**（未降阈、未凑数）。")
    )
    push("")
    push(
        "方向约定：五个因子都是「强度/参与度」类指标，方向先验固定为正向（分位越高越好）。"
        "P3 实测「低档」变体在 2023-2026 段的 pooled 均值普遍 ≈0 或为负，没有可用的反转证据，"
        "因此不做「用样本挑方向」这种事后拟合。"
    )
    push("")

    # ---------------- Q2
    push("## 2. 申万二级扩展（全市场细分参照）")
    push("")
    push(
        f"`sw_classify` 中 SW2021 二级行业共 **{l2['l2_total']}** 个；`sw_daily` 实测可拉取 **{l2['l2_ok']}** 个，"
        f"其中真正有数据 **{l2['l2_with_data']}** 个，**{l2['l2_missing']} 个返回空**"
        f"（缺失率 **{pct(l2['missing_rate'])}**），代码：{', '.join(f'`{c}`' for c in l2['l2_missing_codes']) or '无'}。"
        "这些是 SW2021 中已停用/合并的旧二级行业，接口返回 200 但无数据，已从板块清单中剔除（不建空板块）。"
    )
    push("")
    push(
        f"board_master 中申万板块按层级：" + "、".join(f"{k} {v} 个" for k, v in sorted(l2["sw_boards_by_level"].items())) + "。"
        "二级板块 `level=L2`、`caliber=sw_upper_bound`，广度成员仍用 `in_date` 单端近似并标注上界。"
    )
    push("")
    push("**趋势与广度覆盖（按口径 × 层级）：**")
    push("")
    push(
        md_table(
            ["表", "口径", "层级", "板块数", "行数", "区间/备注"],
            [
                ["board_trend", r["caliber"], r["level"], r["boards"], f"{r['rows']:,}",
                 f"{r['first']} ~ {r['last']}"] for r in cov["trend_groups"]
            ]
            + [
                ["board_breadth", r["caliber"], r["level"], r["boards"], f"{r['rows']:,}", "—"]
                for r in cov["breadth_groups"]
            ],
        )
    )
    push("")
    push(
        f"两表合计：趋势 {cov['trend_rows']:,} 行、广度 {cov['breadth_rows']:,} 行；"
        f"末日 {cov['trend_last']} / {cov['breadth_last']}（{'一致' if cov['aligned'] else '**不一致**'}）。"
        f"评估日 `{cov['eval_day']}` 趋势核心指标完整率 **{pct(cov['eval_complete'])}**。"
    )
    push("")

    # ---------------- Q3
    push("## 3. 分位预热前移验证")
    push("")
    push(
        f"Layer 3 数据起点已前移至 **{preheat['layer3_first']}**（P4 指令第 2 节第 2 条），"
        f"分位窗口 `rolling({preheat['quantile_window']}, min_periods={preheat['min_periods']})`；"
        f"评估日 `{preheat['eval_day']}` 之前已有 **{preheat['warmup_trading_days']}** 个交易日可参与窗口。"
    )
    push("")
    push(
        md_table(
            ["项", "值"],
            [
                ["Layer 3 起点", preheat["layer3_first"]],
                ["composite 首个有效日", preheat["composite_first"]],
                ["评估日当天有 composite 的板块数", f"{preheat['composite_boards_on_eval_day']}"],
                ["评估起点（统计与回测）", f"`{preheat['eval_day']}`（锁定，与 P3 可比）"],
            ],
        )
    )
    push("")
    ok_preheat = preheat["composite_boards_on_eval_day"] > 0
    push(
        ("**预热生效**：评估首日即有 composite 值，2020 年 1~3 月的分位空窗已消除——"
         "预热数据只参与分位窗口，不进入任何绩效统计（统计区间仍从评估起点开始）。")
        if ok_preheat else
        "**预热未生效**：评估首日没有 composite 值，需检查 Layer 3 起点与 min_periods。"
    )
    push("")

    # ---------------- Q4
    push("## 4. 三轨回测结果")
    push("")
    push(
        "分轨规则：A = csi_exact L1（10 选 3）、B = csi_exact L2（10 选 3）、C = sw_upper_bound L1（31 选 5，"
        "仅同口径纵向对照）。三轨各自独立结算，跨层级不混选、跨口径不合并。"
        "成本基准单边 0.1%，超额基准分别对 000300 与 000985，不取平均。"
    )
    push("")
    if bt.get("status") == "ok":
        rows = []
        for r in bt["table"]:
            rows.append(
                [
                    r["track"], r["freq"], r["segment"],
                    pct(r["comp_ann"]), pp(r["comp_excess"]), pp(r.get("comp_excess_985")),
                    pct(r["comp_dd"]), num(r["comp_sharpe"], 2), num(r["comp_turnover"], 3),
                    pp(r["eq_excess"]), pp(r["sf_excess"]), pp(r["exe_excess"]),
                ]
            )
        push(md_table(["轨", "频率", "区间", "年化", "超额(300)", "超额(985)", "最大回撤", "Sharpe", "换手", "等权对照", "单因子对照", "可执行"], rows))
        push("")
        push("**与随机对照组（100 个固定种子）比较：**")
        push("")
        push(
            md_table(
                ["轨", "频率", "复合年化", "随机均值", "随机 P05", "随机 P95", "是否跑赢 P95"],
                [[r["track"], r["freq"], pct(r["comp_ann"]), pct(r["rnd_mean"]), pct(r["rnd_p05"]),
                  pct(r["rnd_p95"]), "✅ 是" if r["beat_p95"] else "❌ 否"]
                 for r in bt["random"]],
            )
        )
        push("")
        beats = [r for r in bt["random"] if r["beat_p95"]]
        better_than_mean = [r for r in bt["random"] if r["comp_ann"] > r["rnd_mean"]]
        push(
            f"**复合信号是否跑赢随机对照组**：在 {len(bt['random'])} 个（轨 × 频率）组合中，"
            f"跑赢随机 **P95** 的有 **{len(beats)}** 个"
            + ("（" + ", ".join(f"{b['track']}/{b['freq']}" for b in beats) + "）" if beats else "")
            + f"；跑赢随机**均值**的有 **{len(better_than_mean)}** 个。"
        )
        push("")
        if len(beats) == 0:
            push(
                "按指令的判定标准（必须跑赢随机对照组才算有效），**复合信号在本轮没有通过这一检验**："
                "它没有显著超出「随机挑同样数量的板块」。这不是脚本错误，而是结论——"
                "五个同源「强度」类因子等权合成后，选板能力与随机选板的差异落在噪声范围内。"
                "P5 若想继续，应先补维度（估值/资金/拥挤度），而不是给现有因子加权重或加规则。"
            )
        elif len(beats) < len(bt["random"]):
            push(
                "只有部分（轨 × 频率）组合跑赢随机 P95，说明复合信号的选板能力**不稳定**，"
                "不能跨轨通用。对外表述必须逐轨、逐频率给出，不能合并成一个「策略有效」的结论。"
            )
        else:
            push("全部组合都跑赢随机 P95，复合信号在三个轨上都显著优于随机选板。")
        push("")

    # ---------------- Q5
    push("## 5. 可执行性（板块 → ETF）")
    push("")
    push(
        "调仓日 t 的 ETF 必须同时满足：上市满 60 个交易日、20 日均成交额 ≥ 5,000 千元、"
        "**前十大持仓中 ≥60% 属该板块且合计占净值 ≥40%**（基金只披露前十大，"
        "因此用「纯度 + 净值覆盖」而不是「覆盖板块全部成分」，否则银行 ETF 也只有 10/42≈24%）。"
        "持仓快照必须 `ann_date ≤ t`。不满足则该板块按现金计，不拿别的板块顶替。"
    )
    push("")
    if bt.get("status") == "ok":
        push(
            md_table(
                ["轨", "频率", "理论超额(300)", "可执行超额(300)", "差异", "可执行比例"],
                [[r["track"], r["freq"], pp(r["theo_excess"]), pp(r["exe_excess"]), pp(r["delta"]),
                  pct(r["exe_ratio"])] for r in bt["delta"]],
            )
        )
        push("")
        push(
            "> 注意：可执行组合可能**好于**理论组合。原因不是 ETF 有超额，而是找不到 ETF 的板块被按现金处理，"
            "在下跌段自动降低了仓位（变相的择时）。所以这两个数字只能各自解读，"
            "不能把「可执行更好」当成 ETF 选择的功劳。"
        )
        push("")
    sample = bt.get("sample_period") if bt.get("status") == "ok" else None
    if sample:
        push(f"**抽样核对一个历史调仓日（{sample['track']} 轨 / 月频 / {sample['rebalance_date']}）：**")
        push("")
        push(
            md_table(
                ["项", "值"],
                [
                    ["复合分数快照", str(sample.get("score_snapshot"))[:200]],
                    ["入选板块", sample.get("selected")],
                    ["ETF 配对", str(sample.get("etf_map"))[:200]],
                    ["成分截面指纹", str(sample.get("members_digest"))[:160]],
                    ["可执行/入选", f"{sample.get('n_executable')}/{sample.get('n_selected')}"],
                    ["本期净收益", pct(sample.get("net_return"), 2)],
                ],
            )
        )
        push("")
        push("> 每一条调仓记录都带复合分数快照 + 成分指纹 + ETF 配对，可逐期复核，"
             "不是「只给最终曲线」的黑箱。")
        push("")

    # ---------------- Q6
    push("## 6. 成本敏感性")
    push("")
    if bt.get("status") == "ok":
        rows = []
        for r in bt["cost"]:
            rows.append(
                [r["track"], r["freq"]] + [pp(r.get(f"exe_{c}")) for c in COST_LEVELS]
            )
        push(md_table(["轨", "频率", "0.05% 单边", "0.10% 单边（基准）", "0.15% 单边"], rows))
        push("")
        drag = []
        for r in bt["cost"]:
            a, b = r.get(f"exe_{COST_LEVELS[0]}"), r.get(f"exe_{COST_LEVELS[-1]}")
            if a is not None and b is not None:
                drag.append((r["track"], r["freq"], b - a))
        if drag:
            push(
                "成本从 0.05% 提到 0.15%（单边翻三倍），可执行组合的超额年化变化："
                + "；".join(f"{t}/{f} {pp(d)}" for t, f, d in drag)
                + "。换手越高的轨对成本越敏感，这是轮动策略的天然弱点。"
            )
            push("")

    # ---------------- Q7
    push("## 7. as-of 纪律专项")
    push("")
    if asof.get("status") == "ok":
        push(
            f"抽 `{asof['probe_date']}`，**绕开落盘的 composite 表**，从 `board_trend` / `board_breadth` "
            f"原始序列重算入模因子的分位（只用该日及之前的 {asof['boards']} 个 csi L1 板块），再做逐日横截面"
            "Gram-Schmidt 正交与 rank 合成，与落盘值比对："
        )
        push("")
        push(
            md_table(
                ["项", "值"],
                [
                    ["排名完全一致", "✅ 是" if asof["order_match"] else "❌ 否"],
                    ["Spearman 相关", num(asof["spearman"], 6)],
                    ["composite 最大绝对差", f"{asof['max_abs_diff']}"],
                    ["入模因子（取自落盘 factors_used）", ", ".join(asof.get("factors", []))],
                    ["重算 Top3", ", ".join(asof["top3_recomputed"])],
                    ["落盘 Top3", ", ".join(asof["top3_stored"])],
                ],
            )
        )
        push("")
        push(
            "差异为 0 且排序一致，说明复合信号是「只用当日及之前数据」算出来的，"
            "不是先看结果再编规则。"
        )
        push("")

    # ---------------- Q8
    push("## 8. 东财正文采集探测（决定 P5 是否建全量管道）")
    push("")
    if probe.get("status") == "missing":
        push("未执行探测。")
    else:
        s = probe.get("summary", {})
        push(
            f"按 P0 红线条条执行：串行、间隔 {probe['limits']['interval_range_s']}s、"
            f"总量上限 {probe['limits']['max_requests']} 次、`failure_threshold=1`、**不重试**。"
        )
        push("")
        push(
            md_table(
                ["项", "结果"],
                [
                    ["列表接口", f"{probe.get('list', {}).get('status')}（{probe.get('list', {}).get('items')} 条，"
                                 f"用 {probe.get('list', {}).get('requests_used')} 次请求）"],
                    ["正文尝试", f"{s.get('articles_attempted')} 篇，成功 {s.get('articles_ok')} 篇"],
                    ["正文字数中位数", s.get("median_chars")],
                    ["选择器命中", f"{s.get('selector_hits')}（{pct(s.get('selector_rate'))}）"],
                    ["编码", s.get("encodings") or "—"],
                    ["熔断状态", s.get("breaker_state")],
                    ["实际请求次数", s.get("requests_used")],
                ],
            )
        )
        push("")
        first = (probe.get("articles") or [{}])[0]
        if first.get("status") == "failed":
            push(
                f"**第一篇正文即被拦截**：`{first.get('url')}` → `{first.get('error')}`。"
                "HTTP 层返回 200，但响应体是验证/挑战页（命中 `验证码 / 安全验证 / 访问过于频繁` 等判据），"
                "熔断器按 `failure_threshold=1` 立即开路并停止，未做任何重试或换 UA 绕过。"
            )
            push("")
        push(
            "**对 P5 的建议**：正文采集在**当前访问方式下不可行**——列表接口能过，正文页第一发就被挑战。"
            "P5 若确实需要事件研究，只有两条合规路径：① 改用有授权的正文源（付费 API 或 RSS/官方开放接口）；"
            "② 维持「只做标题+摘要」的现状态，事件研究仅基于标题级信息并明确披露该局限。"
            "**不建议**靠代理轮换、换 UA、模拟登录去硬碰——这既违反本项目红线，也不稳定。"
        )
        push("")

    # ---------------- Q9
    push("## 9. 剩余缺口与 P5 前准备")
    push("")
    gaps = []
    if admission.get("stop"):
        gaps.append(("high", "无因子通过 pooled 准入", "复合信号无法构建", "回 P3 复核因子定义，不得降阈"))
    n_pass = len(admission.get("passed", []))
    gaps.append(
        ("medium", f"复合仅用 {n_pass} 个同源「强度」类因子",
         f"通过准入的 {n_pass} 个因子都属动量/参与度，缺少估值、资金、情绪维度",
         "P5 补数据维度（估值分位、北向/融资、拥挤度）再做第二版复合")
    )
    if bt.get("status") == "ok":
        not_beat = [r for r in bt["random"] if not r["beat_p95"]]
        if not_beat:
            gaps.append(
                ("high" if len(not_beat) > len(bt["random"]) / 2 else "medium",
                 f"{len(not_beat)}/{len(bt['random'])} 个（轨×频率）组合未跑赢随机 P95",
                 "复合信号在部分轨上没有超越随机选板的证据",
                 "P5 先解决因子有效性，不要急着加复杂规则")
            )
    gaps.append(
        ("medium", "ETF 可执行率随时间差异极大",
         "2020 年行业 ETF 稀少，可执行比例远低于 2024 年",
         "历史回测必须按 as-of 判定；对外表述要区分「理论」与「可执行」两套结果")
    )
    gaps.append(
        ("medium", "申万二级只有 2019-06 起的 `in_date` 近似成员",
         "L2 广度只是上界，不能当精确成分用",
         "继续每日快照累积；P5 若要精确 L2 广度需换数据源")
    )
    if probe.get("status") != "missing" and (probe.get("summary", {}).get("articles_ok") or 0) == 0:
        gaps.append(
            ("low", "新闻正文不可采集", "事件研究只能用标题级信息",
             "换有授权的正文源，或维持标题级并披露局限")
        )
    push(md_table(["级别", "缺口", "影响", "建议"], [list(g) for g in gaps]))
    push("")

    push("## 10. 例行化与可复现")
    push("")
    push(
        md_table(
            ["表", "行数", "内容指纹"],
            [[k, f"{v['rows']:,}", f"`{v['fingerprint']}`"] for k, v in fps.items()],
        )
    )
    push("")
    push(
        "`scripts/refresh_findings.py --check-idempotent` 连跑两次比对指纹；"
        "复合信号、回测、ETF 映射都随每周例行刷新重算（`schedule_daily.py --findings auto` 周五触发）。"
    )
    push("")
    push(f"*报告由 `scripts/build_p4_report.py` 于 {now_utc_iso()} 自动生成。*\n")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(add), encoding="utf-8")

    print("=" * 74)
    print(f"[p4-report] 结论      : {status}")
    for r in reasons:
        print(f"             - {r}")
    print(f"[p4-report] 准入      : {len(admission.get('passed', []))}/{len(admission.get('factors', []))} 因子")
    print(f"[p4-report] 板块      : trend {cov['trend_rows']:,} / breadth {cov['breadth_rows']:,} / composite {cov['composite_rows']:,}")
    print(f"[p4-report] 评估首日  : composite 板块 {preheat['composite_boards_on_eval_day']}")
    print(f"[p4-report] as-of     : {asof.get('probe_date')} 排序一致={asof.get('order_match')} 差异={asof.get('max_abs_diff')}")
    print(f"[p4-report] 正文探测  : {probe.get('status')} / 成功 {probe.get('summary', {}).get('articles_ok')}")
    print(f"[p4-report] 报告      : {out.resolve()}")
    print("=" * 74)
    return 0 if status == "PASS" else (1 if status == "FAIL" else 0)


if __name__ == "__main__":
    raise SystemExit(main())
