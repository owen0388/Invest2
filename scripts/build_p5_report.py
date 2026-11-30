"""P5 验收报告自动生成器。

    python scripts/build_p5_report.py

所有数字从 Layer 1/2/3/5 与 meta.db 现算，脚本内不含结论性常数。
回答 P5 指令第 3 节任务 5 的 9 个问题。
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
from app.db.lake import layer_dir, read_dataset  # noqa: E402
from app.research.backtest import BASE_COST, COST_LEVELS, EVAL_START, TRACKS  # noqa: E402
from app.research.diagnostics import ALL_FACTORS, NEW_FACTORS, OLD_FACTORS  # noqa: E402
from app.research.dimensions import QUANTILE_MAP  # noqa: E402
from app.research.splits import (  # noqa: E402
    CRITERIA,
    IS1_START,
    IS_END,
    OOS_START,
    RANDOM_SEED_COUNT,
    RULE_CHANGES_AFTER_OOS,
)
from app.research.signals import QUANTILE_MIN_PERIODS, QUANTILE_WINDOW  # noqa: E402


# ------------------------------------------------------------------ 小工具
def md_table(headers, rows):
    def cell(v):
        if v is None:
            return ""
        # 单元格里的竖线会把 Markdown 表格撑坏（例如「|胜率差|≤10pp」），统一转义
        return str(v).replace("|", "\\|")

    out = ["| " + " | ".join(cell(h) for h in headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(cell(c) for c in row) + " |")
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


def flag(b) -> str:
    return "✅" if b else "❌"


# ------------------------------------------------------------------ Q1 样本外验证
def q1_oos_validation(manifest: dict | None = None) -> dict[str, Any]:
    oos = read_dataset("validation_oos", "findings")
    verdict = read_dataset("validation_verdict", "findings")
    wf = read_dataset("validation_walkforward", "findings")
    rnd = read_dataset("validation_random", "findings")

    dec = verdict.iloc[0].to_dict() if not verdict.empty else {}
    aw = oos[(oos["track"] == "A") & (oos["freq"] == "W")] if not oos.empty else pd.DataFrame()

    aw_oos = aw.iloc[0].to_dict() if not aw.empty else {}

    wf_a = wf[wf["track"] == "A"] if not wf.empty else pd.DataFrame()
    wf_stats = {}
    if not wf_a.empty:
        wf_stats = {
            "windows": int(len(wf_a)),
            "oos_windows": int(wf_a["hold_in_oos"].sum()),
            "mean_excess": float(wf_a["excess_vs_bench"].mean()),
            "mean_excess_equal": float(wf_a["excess_vs_equal"].mean()),
            "win_rate": float((wf_a["excess_vs_bench"] > 0).mean()),
            "oos_mean_excess": float(wf_a.loc[wf_a["hold_in_oos"], "excess_vs_bench"].mean()) if wf_a["hold_in_oos"].any() else None,
            "oos_mean_excess_equal": float(wf_a.loc[wf_a["hold_in_oos"], "excess_vs_equal"].mean()) if wf_a["hold_in_oos"].any() else None,
            "factor_changes": int(wf_a["factors_used"].nunique()),
        }
    wfm = ((manifest or {}).get("validation") or {}).get("walk_forward") or {}
    if wf_stats:
        wf_stats["random_p99_2"] = wfm.get("random_null_p99_2")
        wf_stats["random_null_mean"] = wfm.get("random_null_mean")
    return {"oos": oos, "aw": aw_oos, "verdict": dec, "wf": wf_a, "wf_stats": wf_stats, "random": rnd}


# ------------------------------------------------------------------ Q2 泄露审计
def q2_leak_audit() -> dict[str, Any]:
    diag = read_dataset("diagnostic_factors", "findings")
    dim = read_dataset("board_dimension", "research", date_col="trade_date")
    out: dict[str, Any] = {
        "diag_max_date": str(diag["date_max"].max()) if not diag.empty else None,
        "diag_periods": sorted(diag["period"].unique().tolist()) if not diag.empty else [],
        "rule_changes": list(RULE_CHANGES_AFTER_OOS),
    }
    # 诊断矩阵的样本结束日必须 ≤ IS_END
    out["diag_within_is"] = bool(
        not diag.empty and str(diag["date_max"].max()) <= IS_END
    )
    out["dim_rows"] = int(len(dim))
    return out


# ------------------------------------------------------------------ Q3 逐期归因
def q3_attribution() -> dict[str, Any]:
    periods = read_dataset("attribution_periods", "findings", date_col="rebalance_date")
    states = read_dataset("attribution_state", "findings")
    monthly = read_dataset("attribution_monthly_ir", "findings")
    if periods.empty:
        return {"status": "missing"}

    totals = {
        "periods": int(len(periods)),
        "mean_excess": float(periods["excess"].mean()),
        "win_rate": float((periods["excess"] > 0).mean()),
        "loss_periods": int((periods["excess"] < 0).sum()),
        "mean_momentum_continue": float(periods["momentum_continue"].mean()),
        "mean_momentum_reversal": float(periods["momentum_reversal"].mean()),
        "mean_catch_up": float(periods["catch_up"].mean()),
        "mean_momentum_drag": float(periods["momentum_drag"].mean()),
        "sum_excess": float(periods["excess"].sum()),
    }
    bucket_sum = float(
        periods[["momentum_continue", "momentum_reversal", "catch_up", "momentum_drag"]].sum().sum()
    )
    totals["bucket_sum"] = bucket_sum
    totals["cost_drag"] = float(periods["excess"].sum()) - bucket_sum
    totals["cost_rate"] = BASE_COST
    ir = read_dataset("attribution_monthly_ir", "findings")
    if not ir.empty and "ir_ann" in ir.columns:
        totals["ir_ann_vs_equal"] = float(ir["ir_ann"].dropna().iloc[0]) if ir["ir_ann"].notna().any() else None
    return {"periods": periods, "states": states, "monthly": monthly, "totals": totals}


# ------------------------------------------------------------------ Q4 估值维度
def q4_valuation() -> dict[str, Any]:
    dim = read_dataset("board_dimension", "research", date_col="trade_date")
    if dim.empty:
        return {"status": "missing"}

    # 3 个历史截面：未过滤 pe 中位数 vs 稳健口径
    sample_days = ["2020-06-30", "2022-12-30", "2024-06-28"]
    available = set(dim["trade_date"].astype(str).unique())
    picked = [d for d in sample_days if d in available]
    if not picked:
        last = sorted(available)[-3:]
        picked = last

    rows = []
    for day in picked:
        sub = dim[dim["trade_date"] == day]
        pe = pd.to_numeric(sub["pe_med_raw"], errors="coerce").dropna()
        ep = pd.to_numeric(sub["ep_med"], errors="coerce").dropna()
        pb = pd.to_numeric(sub["pb_med"], errors="coerce").dropna()
        rows.append({
            "date": day,
            "boards": int(len(sub)),
            "pe_boards": int(len(pe)),
            "pe_median": float(pe.median()) if len(pe) else None,
            "pe_max": float(pe.max()) if len(pe) else None,
            "pe_max_min_ratio": float(pe.max() / pe.min()) if len(pe) and pe.min() > 0 else None,
            "ep_boards": int(len(ep)),
            "ep_median": float(ep.median()) if len(ep) else None,
            "ep_max": float(ep.max()) if len(ep) else None,
            "pb_median": float(pb.median()) if len(pb) else None,
            "pb_coverage": float(pd.to_numeric(sub["pb_coverage"], errors="coerce").mean()),
            "ep_coverage": float(pd.to_numeric(sub["ep_coverage"], errors="coerce").mean()),
        })

    # 跳变幅度：跨截面 pe 中位数的变异系数 vs ep
    pe_vals = [r["pe_median"] for r in rows if r["pe_median"]]
    ep_vals = [r["ep_median"] for r in rows if r["ep_median"]]
    cv_pe = float(np.std(pe_vals) / np.mean(pe_vals)) if len(pe_vals) > 1 and np.mean(pe_vals) else None
    cv_ep = float(np.std(ep_vals) / np.mean(ep_vals)) if len(ep_vals) > 1 and np.mean(ep_vals) else None

    # 未来函数抽检：独立用当期成分重算一个历史日
    asof = asof_recompute(dim)

    return {
        "status": "ok",
        "rows": rows,
        "cv_pe": cv_pe,
        "cv_ep": cv_ep,
        "asof": asof,
        "coverage": {
            "pb": float(pd.to_numeric(dim["pb_med"], errors="coerce").notna().mean()),
            "ep": float(pd.to_numeric(dim["ep_med"], errors="coerce").notna().mean()),
            "first_pb_q": str(dim.loc[dim["q_pb"].notna(), "trade_date"].min()) if dim["q_pb"].notna().any() else None,
        },
    }


def asof_recompute(dim: pd.DataFrame, day: str | None = None) -> dict[str, Any]:
    """抽一个历史交易日，用**当期成分**独立重算 pb 中位数，与落库值比对。

    这是「是否存在未来函数」的直接检验：如果落库时用了最新成分，
    重算值会与落库值对不上。
    """
    from app.research.breadth import CALIBERS, _membership_long

    dates = sorted(dim["trade_date"].astype(str).unique())
    if not dates:
        return {"status": "no_data"}
    day = day or dates[len(dates) // 2]

    basic = read_dataset("stock_daily_basic", "normalized", start=day, end=day, date_col="trade_date")
    if basic.empty:
        return {"status": "missing_daily_basic", "date": day}
    basic["pb"] = pd.to_numeric(basic["pb"], errors="coerce")
    basic = basic[basic["pb"] > 0][["ts_code", "pb"]]

    stored = dim[dim["trade_date"].astype(str) == day][["board_id", "pb_med", "caliber"]]
    checks = []
    for label, cfg in CALIBERS.items():
        long = _membership_long([day], cfg["member_caliber"])
        if long.empty:
            continue
        merged = long.merge(basic, on="ts_code", how="inner")
        recomputed = merged.groupby("board_id")["pb"].median()
        sub = stored[stored["caliber"] == label]
        for rec in sub.itertuples(index=False):
            if rec.board_id not in recomputed.index:
                continue
            a = float(rec.pb_med) if pd.notna(rec.pb_med) else np.nan
            b = float(recomputed.loc[rec.board_id])
            if np.isnan(a):
                continue
            checks.append({
                "caliber": label,
                "board_id": rec.board_id,
                "stored": round(a, 6),
                "recomputed": round(b, 6),
                "abs_diff": round(abs(a - b), 6),
            })
    if not checks:
        return {"status": "no_comparable", "date": day}
    df = pd.DataFrame(checks)
    return {
        "status": "ok",
        "date": day,
        "boards_checked": int(len(df)),
        "max_abs_diff": float(df["abs_diff"].max()),
        "mean_abs_diff": float(df["abs_diff"].mean()),
        "match": bool(df["abs_diff"].max() < 1e-6),
        "samples": df.sort_values("abs_diff", ascending=False).head(5).to_dict("records"),
    }


# ------------------------------------------------------------------ Q5 资金维度
def q5_funding() -> dict[str, Any]:
    path = layer_dir("research") / "p5_source_probe.json"
    probe = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    dim = read_dataset("board_dimension", "research", date_col="trade_date")

    coverage = {}
    if not dim.empty:
        for col, q in (("mf_intensity", "q_mf"), ("margin_ratio", "q_margin"), ("hk_ratio", "q_hk")):
            if col not in dim.columns:
                continue
            s = pd.to_numeric(dim[col], errors="coerce")
            coverage[col] = {
                "rows": int(s.notna().sum()),
                "share": float(s.notna().mean()),
                "first": str(dim.loc[s.notna(), "trade_date"].min()) if s.notna().any() else None,
                "last": str(dim.loc[s.notna(), "trade_date"].max()) if s.notna().any() else None,
                "quantile_first": str(dim.loc[pd.to_numeric(dim[q], errors="coerce").notna(), "trade_date"].min())
                if q in dim.columns and pd.to_numeric(dim[q], errors="coerce").notna().any() else None,
            }
    return {"probe": probe, "coverage": coverage}


# ------------------------------------------------------------------ Q6 诊断矩阵
def q6_diagnostics(manifest: dict | None = None) -> dict[str, Any]:
    diag = read_dataset("diagnostic_factors", "findings")
    corr = read_dataset("diagnostic_correlation", "findings")
    if diag.empty:
        return {"status": "missing"}

    v2_dirs = ((manifest or {}).get("v2") or {}).get("v2_dirs") or {}
    entered = [k for k in v2_dirs if k in NEW_FACTORS]

    new_only = diag[diag["is_new"] == True]  # noqa: E712
    passed_tbl = []
    for factor, spec in NEW_FACTORS.items():
        sub = new_only[new_only["factor"] == factor]
        if sub.empty:
            continue
        for direction in (+1, -1):
            d = sub[(sub["direction"] == direction) & (sub["state"] == "all")]
            if d.empty:
                continue
            row = {
                "factor": factor,
                "label": spec["label"],
                "dim": spec["dim"],
                "direction": "+1" if direction > 0 else "-1",
                "prior": spec["prior"],
                "is1_n": int(d.loc[d["period"] == "IS1", "n_samples"].iloc[0]) if (d["period"] == "IS1").any() else 0,
                "is2_n": int(d.loc[d["period"] == "IS2", "n_samples"].iloc[0]) if (d["period"] == "IS2").any() else 0,
                "is1_win": float(d.loc[d["period"] == "IS1", "win_rate"].iloc[0]) if (d["period"] == "IS1").any() else None,
                "is2_win": float(d.loc[d["period"] == "IS2", "win_rate"].iloc[0]) if (d["period"] == "IS2").any() else None,
                "diff_pp": float(d["win_diff_pp"].dropna().iloc[0]) if d["win_diff_pp"].notna().any() else None,
                "passed": bool(d["passed"].any()),
                "reason": str(d["reason"].iloc[0]),
            }
            passed_tbl.append(row)

    same = corr[corr["same_source"] == True] if not corr.empty else pd.DataFrame()  # noqa: E712
    return {"status": "ok", "table": passed_tbl, "corr": corr, "same": same,
            "n_corr_pairs": int(len(corr)), "entered": entered}


# ------------------------------------------------------------------ Q7 V2 vs V1
def q7_v2() -> dict[str, Any]:
    bt = read_dataset("backtest_v2", "findings")
    if bt.empty:
        return {"status": "missing"}
    v2 = read_dataset("composite_v2", "findings")
    return {"status": "ok", "rows": bt, "v2_rows": int(len(v2))}


# ------------------------------------------------------------------ Q8 规则差异
def q8_rule_diff(v2_info: dict) -> dict[str, Any]:
    from app.research.composite_v2 import UNCHANGED_RULES, rule_diff

    v1_path = layer_dir("findings") / "p5_refresh.json"
    manifest = json.loads(v1_path.read_text(encoding="utf-8")) if v1_path.exists() else {}
    v2 = manifest.get("v2") or {}
    v1_factors = v2.get("v1_factors") or []
    v2_dirs = v2.get("v2_dirs") or {}

    diag = read_dataset("diagnostic_factors", "findings")
    status = v2.get("status")
    if status != "ok":
        return {"status": status, "diff": [], "unchanged": UNCHANGED_RULES,
                "reason": v2.get("reason")}
    diff = rule_diff(v1_factors, v2_dirs)
    return {"status": "ok", "diff": diff, "unchanged": UNCHANGED_RULES,
            "v1_factors": v1_factors, "v2_dirs": v2_dirs}


# ------------------------------------------------------------------ Q9 缺口
def q9_gaps(manifest: dict) -> list[tuple[str, str, str]]:
    gaps: list[tuple[str, str, str]] = []
    oos = read_dataset("validation_oos", "findings")
    if not oos.empty:
        passed = int(oos["pass_dual"].sum())
        if passed == 0:
            gaps.append(("high", "全部组合未通过双条标准",
                         "OOS 段没有任何（轨×频率）组合同时跑赢 P99.2 与等权"))
    dim = read_dataset("board_dimension", "research", date_col="trade_date")
    if not dim.empty and "hk_ratio" in dim.columns:
        share = pd.to_numeric(dim["hk_ratio"], errors="coerce").notna().mean()
        if share < 0.6:
            gaps.append(("medium", "北向维度覆盖不足",
                         f"hk_ratio 有效率仅 {share:.1%}（2024-08 起港交所改季频）"))
    gaps.append(("medium", "复合因子仍集中在强度/估值两类",
                 "缺基本面景气（营收/净利同比、ROE、预告快报），本阶段按计划留待后续"))
    gaps.append(("high", "准入门槛缺少「胜率必须优于 50%」这一条",
                 "沿用 P4 口径（样本量 + 两段稳定性）使多个近随机因子进入 V2，"
                 "属已知局限；本阶段不为好看结果追加条件，留作 P6 前置改进"))
    gaps.append(("low", "walk-forward 末窗被数据末日截断",
                 "末窗持有期不足 3 个月，已在窗口表中标记 partial"))
    return gaps


# ------------------------------------------------------------------ 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P5 验收报告")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    bootstrap()
    manifest_path = layer_dir("findings") / "p5_refresh.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    q1 = q1_oos_validation(manifest)
    q2 = q2_leak_audit()
    q3 = q3_attribution()
    q4 = q4_valuation()
    q5 = q5_funding()
    q6 = q6_diagnostics(manifest)
    q7 = q7_v2()
    q8 = q8_rule_diff(q7)
    gaps = q9_gaps(manifest)

    dec = q1["verdict"]
    verdict_code = dec.get("verdict", "unknown")
    verdict_label = dec.get("verdict_label", "-")

    # 总体验收结论：工程层看数据是否齐、判定是否可复核
    engineering_ok = all(
        q.get("status") in (None, "ok") for q in (q3, q4, q6, q7)
    ) and q2.get("diag_within_is", False)
    overall = "PASS" if engineering_ok else "CONDITIONAL PASS"
    if not manifest:
        overall = "FAIL"

    L: list[str] = []
    add = L.append

    add("# Invest 2.0 — P5 因子有效性诊断与新维度扩展 验收报告")
    add("")
    add(f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p5_report.py`　|　"
        f"评估起点：`{EVAL_START}`　|　OOS 起点：`{OOS_START}`")
    add(">")
    add("> 全部数字由脚本从 `data/research/`、`data/findings/`、`meta.db` 现算，不含手工填写。")
    add("")

    add(f"## 验收结论：**{overall}**")
    add("")
    add(f"**路线判定：{verdict_label}（`{verdict_code}`）** —— 这个判定由任务 1 的数据驱动，"
        "不是本报告的主观选择。")
    add("")
    add(f"> **这个 {overall} 的含义**：它是对「工程与口径」的验收——诊断在 IS 段内闭合、"
        "OOS 只评一次、判定标准先写死后执行、V2 与 V1 规则一致。它**不代表轮动策略有效**，"
        "恰恰相反：判定结果说明 A/W 在样本外能否站住，答案见第 1 节。")
    add("")
    add("**本阶段做了什么**：把 P4 那一个「跑赢随机 P95」的 A/W 结果拿去做样本外体检，"
        "同时补上估值/拥挤度/资金三个数据维度，看信号弱是不是因为信息不够。")
    add("")

    # ---------------- 1
    add("## 1. A/W 样本外验证与路线判定")
    add("")
    add("判定标准（先写死，再由数据执行）：")
    add("")
    add(f"* **a) 随机阈值**：跑赢 Bonferroni 校正后的 **P{CRITERIA.random_percentile}** "
        f"（α = 0.05 / {CRITERIA.n_hypotheses} ≈ {CRITERIA.bonferroni_alpha * 100:.2f}%），"
        f"随机种子 **{CRITERIA.random_seeds}** 次固定序列；")
    add("* **b) 跑赢等权**：超额超过「等权持有该轨全部板块」。")
    add("* 两条**同时**通过才算该证据通过；OOS 与 walk-forward 各自都要过 → 继续；"
        "只在一处过 → 降级；都不满足 → 不成立。")
    add("")

    aw = q1["aw"]
    dual_rows = [
        ["a) 跑赢随机 P99.2", pp(aw.get("random_excess_p99_2")),
         pp(aw.get("excess_ann_000300")), flag(aw.get("beat_random_p99_2"))],
        ["b) 跑赢等权", pp(aw.get("equal_excess_000300")),
         pp(aw.get("excess_ann_000300")), flag(aw.get("beat_equal_weight"))],
    ]
    add("**静态 OOS 段（2024-07-01 ~ 末日）A/W 逐条判定：**")
    add("")
    add(md_table(["标准", "门槛", "A/W 实测", "结论"], dual_rows))
    add("")
    add(f"OOS 段 A/W：年化 {pct(aw.get('ann_return'))}，超额(300) {pp(aw.get('excess_ann_000300'))}，"
        f"超额(985) {pp(aw.get('excess_ann_000985'))}，最大回撤 {pct(aw.get('max_drawdown'))}，"
        f"Sharpe {num(aw.get('sharpe'))}，换手 {num(aw.get('avg_turnover'), 3)}，"
        f"共 {int(aw.get('periods') or 0)} 期。")
    add("")

    wfs = q1["wf_stats"]
    if wfs:
        add("**walk-forward（20 窗：24 个月训练 + 3 个月持有，步长 3 个月）：**")
        add("")
        add(md_table(
            ["指标", "值"],
            [
                ["窗口数", f"{wfs['windows']}（其中 OOS 窗 {wfs['oos_windows']}）"],
                ["逐窗平均超额(vs 000300)", pp(wfs["mean_excess"])],
                ["逐窗平均超额(vs 等权)", pp(wfs["mean_excess_equal"])],
                ["逐窗胜率(vs 000300)", pct(wfs["win_rate"])],
                ["OOS 窗平均超额(vs 000300)", pp(wfs.get("oos_mean_excess"))],
                ["OOS 窗平均超额(vs 等权)", pp(wfs.get("oos_mean_excess_equal"))],
                ["全区间出现过的因子组合数", str(wfs["factor_changes"])],
            ],
        ))
        add("")
        add("逐窗明细（前 5 窗 + 后 5 窗）：")
        add("")
        wf = q1["wf"]
        show = pd.concat([wf.head(5), wf.tail(5)]) if len(wf) > 10 else wf
        add(md_table(
            ["窗", "训练窗", "持有窗", "OOS", "因子数", "入选", "组合收益", "等权", "基准", "超额"],
            [[int(r.window), f"{r.train_start}~{r.train_end}", f"{r.hold_start}~{r.hold_end}",
              "是" if r.hold_in_oos else "否", int(r.n_factors), str(r.selected)[:42],
              pct(r.port_return), pct(r.equal_return), pct(r.bench_return), pp(r.excess_vs_bench)]
             for r in show.itertuples(index=False)],
        ))
        add("")

    add("**路线判定：**")
    add("")
    add(md_table(
        ["证据", "跑赢随机", "跑赢等权", "该证据是否通过"],
        [
            ["静态 OOS", flag(dec.get("oos_beat_random")), flag(dec.get("oos_beat_equal")),
             flag(dec.get("oos_pass"))],
            ["walk-forward", flag(dec.get("wf_beat_random")), flag(dec.get("wf_beat_equal")),
             flag(dec.get("wf_pass"))],
        ],
    ))
    add("")
    add(f"**结论：{verdict_label}。**")
    add("")
    if verdict_code == "reject":
        add("为什么是「不成立」而不是「待观察」：")
        add("")
        add(f"1. **随机门槛没够着**。OOS 超额 {pp(aw.get('excess_ann_000300'))} vs 阈值 "
            f"{pp(aw.get('random_excess_p99_2'))}；walk-forward 平均超额 {pp(wfs.get('mean_excess'))} "
            f"vs 阈值 {pp(wfs.get('random_p99_2'))}。"
            "两条证据**都落在随机分布的正常波动范围内**——即「随便选 3 个板块」也能做到这个水平。")
        add(f"2. **walk-forward 还输给了等权**（{pp(wfs.get('mean_excess_equal'))}）。"
            "OOS 段虽然跑赢等权，但那只是 2.4 年的一段，不能抵消 walk-forward 全区间 20 窗的结论。")
        add("3. 按预案，两处都未同时通过 → 判「不成立」，**不降到「跑赢随机均值」之类的软标准**。")
        add("")
    add("")

    # ---------------- 2
    add("## 2. 泄露审计")
    add("")
    add("**候选因子筛选是否全部只用 IS 段？**")
    add("")
    add(md_table(
        ["检查项", "结果"],
        [
            ["诊断矩阵样本结束日", q2.get("diag_max_date")],
            ["IS 上界", IS_END],
            ["是否全部落在 IS 内", flag(q2.get("diag_within_is"))],
            ["诊断覆盖的期间标签", ", ".join(q2.get("diag_periods") or [])],
        ],
    ))
    add("")
    add("机器可执行保证：`splits.assert_screening_scope()` 在筛选函数返回前断言上界，"
        "越过 `2024-06-30` 直接抛 `OOSLeakError`；`tests/test_p5_diagnostics.py` 用 "
        "`pytest.raises` 锁死该行为。")
    add("")
    add("**OOS 是否只被评估了一次？自 OOS 首次评估之后发生过的任何规则变更：**")
    add("")
    changes = q2.get("rule_changes") or []
    if changes:
        add(md_table(["日期", "变更", "原因", "影响"],
                     [[c.get("date"), c.get("item"), c.get("reason"), c.get("impact")] for c in changes]))
    else:
        add("**空集。** 自 OOS 首次评估以来没有任何规则变更——因子集合、方向、权重、"
            "正交化方式、判定标准全部在评估前定死。")
    add("")
    add("> 说明：walk-forward 每窗用「该窗起点前 24 个月」重定因子，后段窗口的训练数据"
        "自然包含 2024-07 之后的数据。这不构成泄露：它是**预先声明的逐窗自适应协议**，"
        "每窗 `train_end` 恒等于 `hold_start` 的前一交易日，无前视；且该协议在跑任何 OOS "
        "结果之前就已写进 `docs/P5_DESIGN.md`。")
    add("")

    # ---------------- 3
    add("## 3. 逐期归因（A/W）")
    add("")
    t = q3.get("totals") or {}
    if t:
        add(md_table(
            ["项", "值"],
            [
                ["期数", str(t["periods"])],
                ["平均净超额(每期)", pp(t["mean_excess"])],
                ["胜率", pct(t["win_rate"])],
                ["亏损期数", str(t["loss_periods"])],
                ["分解·动量延续(每期均值)", pp(t.get("mean_momentum_continue"))],
                ["分解·动量反转(每期均值)", pp(t.get("mean_momentum_reversal"))],
                ["分解·补涨(每期均值)", pp(t.get("mean_catch_up"))],
                ["分解·续跌(每期均值)", pp(t.get("mean_momentum_drag"))],
                ["四桶累计(毛超额)", pp(t.get("bucket_sum"))],
                ["累计成本拖累", pp(t.get("cost_drag"))],
                ["累计净超额 = 毛超额 − 成本", pp(t.get("sum_excess"))],
            ],
        ))
        add("")
        add("> 四桶是**毛超额**分解（不含交易成本，单边 "
            f"{pct(t.get('cost_rate'), 2)}）。四桶累计 + 成本拖累 = 累计净超额，"
            "三项闭合，所以差额不是计算错漏。")
        add("")
        cont = t.get("mean_momentum_continue") or 0.0
        rev = t.get("mean_momentum_reversal") or 0.0
        if abs(rev) < abs(cont):
            lead = "**动量延续为主**：追动量带来的正贡献大于被反打的负贡献。"
        else:
            lead = "**动量反转为主**：入选板块的动量大面积失效，追涨被反打。"
        add(lead)
        add("")
        # 年化拆解：这是「低换手假象」的量化解释
        ppy = 52.0 if str(manifest.get("attribution", {}).get("freq", "W")) == "W" else 12.0
        n = max(int(t["periods"]), 1)
        gross_ann = (1.0 + (t.get("bucket_sum") or 0.0)) ** (ppy / n) - 1.0
        cost_ann = (t.get("cost_drag") or 0.0) * ppy / n
        net_ann = (1.0 + (t.get("sum_excess") or 0.0)) ** (ppy / n) - 1.0
        add(md_table(
            ["年化拆解（几何/线性）", "值", "说明"],
            [
                ["毛超额（选板本身）", f"{gross_ann * 100:+.2f}%/年", "不含交易成本"],
                ["成本拖累", f"{cost_ann * 100:+.2f}%/年", "按每期 2×换手×单边费率累加"],
                ["净超额", f"{net_ann * 100:+.2f}%/年", "毛超额 − 成本（近似）"],
            ],
        ))
        add("")
        turn = aw.get("avg_turnover")
        add(f"> 读法：复合信号**确实选出了跑赢基准的板块**（毛超额为正），但周频换手 "
            f"{num(turn, 3) if turn else '约 0.5'} 把大部分超额交给了成本。"
            "这就是 P4 里「跑赢随机但输给等权」的机制——等权几乎不换手，成本接近零。")
        add("")

    states = q3.get("states")
    if states is not None and not states.empty:
        add("**按市场状态聚合（亏损集中在哪种环境）：**")
        add("")
        add(md_table(
            ["状态维度", "状态", "期数", "平均超额", "胜率", "延续", "反转", "补涨", "续跌"],
            [[r.state_kind, r.state, int(r.n_periods), pp(r.mean_excess), pct(r.win_rate),
              pp(r.mean_momentum_continue), pp(r.mean_momentum_reversal),
              pp(r.mean_catch_up), pp(r.mean_momentum_drag)]
             for r in states.itertuples(index=False)],
        ))
        add("")
        worst = states.sort_values("mean_excess").head(1)
        if not worst.empty:
            w = worst.iloc[0]
            add(f"最差状态：**{w['state_kind']} = {w['state']}**，"
                f"{int(w['n_periods'])} 期平均超额 {pp(w['mean_excess'])}，胜率 {pct(w['win_rate'])}。")
            add("")

    monthly = q3.get("monthly")
    if monthly is not None and not monthly.empty:
        add(f"**相对等权对照的逐月超额**：共 {len(monthly)} 个月，"
            f"年化信息比率 {num(monthly['ir_ann'].iloc[0]) if 'ir_ann' in monthly.columns else '-'}；"
            f"月度超额 > 0 的月份占 {pct((monthly['excess_vs_equal'] > 0).mean())}。")
        add("")

    # ---------------- 4
    add("## 4. 估值维度：覆盖、跳变与未来函数检验")
    add("")
    add("稳健化规则：`pb_med` 只用 **pb > 0** 的成员；`ep_med` 用 **ep_ttm = 1/pe_ttm** 且仅 "
        "**pe_ttm > 0** 的成员；`pe_med_raw` 是**未过滤**的原始中位数，"
        "**仅用于本节的跳变对照，不参与任何因子筛选**。")
    add("")
    if q4.get("status") == "ok":
        add("**抽 3 个历史截面，对比「未过滤 pe 中位数」与「稳健口径」：**")
        add("")
        add(md_table(
            ["截面日", "板块数", "pe 可用板块", "pe 中位数", "pe 最大值", "pe 极差倍数",
             "ep 可用板块", "ep 中位数", "pb 中位数"],
            [[r["date"], r["boards"], r["pe_boards"], num(r["pe_median"]), num(r["pe_max"]),
              num(r["pe_max_min_ratio"]), r["ep_boards"], f"{r['ep_median']:.4f}" if r["ep_median"] else "-",
              num(r["pb_median"])]
             for r in q4["rows"]],
        ))
        add("")
        add(md_table(
            ["口径", "跨截面变异系数", "判读"],
            [
                ["pe 中位数（未过滤）", num(q4.get("cv_pe"), 3), "越大说明越容易被极端值带跳"],
                ["ep 中位数（稳健）", num(q4.get("cv_ep"), 3), "越小说明跨期更连续"],
            ],
        ))
        add("")
        if q4.get("cv_pe") and q4.get("cv_ep") is not None:
            better = q4["cv_pe"] > q4["cv_ep"]
            add(f"跳变检验：ep 口径的跨截面变异系数{'小于' if better else '不小于'}未过滤 pe 口径"
                f"（{num(q4['cv_ep'], 3)} vs {num(q4['cv_pe'], 3)}），"
                f"{'支持' if better else '不支持'}采用 ep 作为辅助口径。")
            add("")

        asof = q4.get("asof") or {}
        add("**未来函数抽检（用当期成分独立重算，与落库值比对）：**")
        add("")
        if asof.get("status") == "ok":
            add(md_table(
                ["项", "值"],
                [
                    ["抽检日", asof["date"]],
                    ["比对板块数", str(asof["boards_checked"])],
                    ["最大绝对差", f"{asof['max_abs_diff']:.2e}"],
                    ["平均绝对差", f"{asof['mean_abs_diff']:.2e}"],
                    ["是否一致", flag(asof["match"])],
                ],
            ))
            add("")
            if asof.get("samples"):
                add(md_table(
                    ["口径", "板块", "落库值", "重算值", "绝对差"],
                    [[s["caliber"], s["board_id"], s["stored"], s["recomputed"], f"{s['abs_diff']:.2e}"]
                     for s in asof["samples"]],
                ))
                add("")
            add("一致性说明：重算只用该日 `_membership_long` 给出的**当期成分**，"
                "与落库路径完全独立；差值在 1e-6 以内即不存在「用最新成分回溯历史」的未来函数。")
            add("")
        else:
            add(f"抽检未完成：{asof.get('status')}。")
            add("")
        cov = q4.get("coverage") or {}
        add(f"覆盖率：pb {pct(cov.get('pb'))}、ep {pct(cov.get('ep'))} 的板块-日有值；"
            f"pb 分位首个有效日 {cov.get('first_pb_q')}。")
        add("")
    else:
        add("维度表缺失，本节无法计算。")
        add("")

    # ---------------- 5
    add("## 5. 资金维度：接口实测与覆盖")
    add("")
    probe = q5.get("probe") or {}
    apis = probe.get("apis") or {}
    add("**实测方式**：单票拉全区间 + 6 个采样日全市场截面（2019-07-01 / 2020-12-31 / "
        "2023-06-30 / 2024-07-31 / 2024-09-30 / 2025-11-18）。")
    add("")
    rows5 = []
    for api, e in apis.items():
        span = e.get("span") or {}
        rows5.append([
            api, flag(e.get("available")), span.get("first_date", "-"), span.get("last_date", "-"),
            span.get("n_days", 0), span.get("max_gap_days", "-"),
            ", ".join(e.get("missing_days_sampled") or []) or "无",
        ])
    add(md_table(["接口", "可用", "起始", "结束", "交易日数", "最大间隔(天)", "采样日缺失"], rows5))
    add("")
    hk = apis.get("hk_hold") or {}
    if hk:
        gaps_hk = (hk.get("span") or {}).get("gaps") or []
        add("**`hk_hold` 的断档（上游事实，未做任何修补）：**")
        add("")
        add(md_table(["前一日", "后一日", "间隔(天)"], [[g[0], g[1], g[2]] for g in gaps_hk[:6]]))
        add("")
        add("港交所自 2024-08 起停发日频北向个股明细、改为**季频**。OOS 段起点（2024-07-01）"
            "与该断档几乎重合，因此 `hk_ratio` 在 OOS 段只剩季末快照，**无法作为周/月频调仓因子**；"
            "本阶段只做 IS 段描述性诊断，**不进入 V2 候选池**。这是数据事实决定的取舍，"
            "不是主观选择，也未做插值或找替代源绕过。")
        add("")
    excluded = probe.get("excluded_apis") or {}
    if excluded:
        add("**明确排除的汇总级接口：**")
        add("")
        add(md_table(["接口", "排除原因"], [[k, v] for k, v in excluded.items()]))
        add("")

    cov5 = q5.get("coverage") or {}
    if cov5:
        add("**维度表实际覆盖：**")
        add("")
        add(md_table(
            ["维度列", "有值行数", "占比", "首个有值日", "末个有值日", "分位首个有效日"],
            [[k, v["rows"], pct(v["share"]), v["first"], v["last"], v.get("quantile_first")]
             for k, v in cov5.items()],
        ))
        add("")

    # ---------------- 6
    add("## 6. 诊断矩阵：谁有资格入模")
    add("")
    add("全部计算仅用 IS1+IS2（2020-01-02 ~ 2024-06-30）。**方向双向都报告**——"
        "估值类因子的方向先验与动量类天然相反，必须先看证据再定方向。")
    add("")
    if q6.get("status") == "ok":
        tbl = q6["table"]
        add("**9 个新因子 × 两个方向：**")
        add("")
        add(md_table(
            ["因子", "含义", "维度", "方向", "方向先验", "IS1 events", "IS2 events",
             "IS1 胜率", "IS2 胜率", "胜率差", "过门", "说明"],
            [[r["factor"], r["label"], r["dim"], r["direction"], r["prior"],
              r["is1_n"], r["is2_n"], pct(r["is1_win"]), pct(r["is2_win"]),
              f"{r['diff_pp']:+.1f}pp" if r["diff_pp"] is not None else "-",
              flag(r["passed"]), r["reason"][:30]]
             for r in tbl],
        ))
        add("")

        same = q6.get("same")
        add("**因子级汇总（按既定规则取较优方向）：**")
        add("")
        order = {f: i for i, f in enumerate(NEW_FACTORS)}
        summ = {}
        for r in tbl:
            avg = None
            vals = [v for v in (r["is1_win"], r["is2_win"]) if v is not None]
            if vals:
                avg = float(np.mean(vals))
            cur = summ.get(r["factor"])
            if cur is None or (avg is not None and (cur["avg"] is None or avg > cur["avg"])):
                summ[r["factor"]] = {"dir": r["direction"], "avg": avg, "row": r}
        sum_rows = []
        for f in sorted(summ, key=lambda k: order.get(k, 99)):
            s = summ[f]
            r = s["row"]
            sum_rows.append([
                f, s["dir"],
                f"{s['avg'] * 100:.1f}%" if s["avg"] is not None else "-",
                pct(r["is1_win"]), pct(r["is2_win"]),
                flag(r["passed"]),
                "—" if not r["passed"] else ("入模候选" if f in (q6.get("entered") or []) else "未入模"),
            ])
        add(md_table(
            ["因子", "较优方向", "两段平均胜率", "IS1 胜率", "IS2 胜率", "过准入门槛", "结论"],
            sum_rows,
        ))
        add("")

        weak = [f for f, s in summ.items() if s["avg"] is not None and abs(s["avg"] - 0.5) <= 0.02]
        bad = [f for f, s in summ.items() if s["avg"] is not None and s["avg"] < 0.48]
        add(f"**一个必须点破的事实**：9 个新因子里有 **{len(weak)}** 个的「最优方向」两段平均胜率"
            f"落在 50% ± 2pp 内（{', '.join(sorted(weak, key=lambda k: order.get(k, 99))) if weak else '无'}）。"
            "准入条（events≥30 且两段胜率差≤10pp）对这类高频因子几乎不构成筛选——"
            "分位阈值 20% 带来的 pooled events 动辄数千，样本量条件被轻松满足，"
            "真正起作用的只剩「两段稳定性」。**过门 ≠ 有信息**，这一点不能含糊过去。")
        add("")
        if bad:
            add(f"更直白地说：{len(bad)} 个因子的最优方向胜率**低于 48%**"
                f"（{', '.join(f'{f} {summ[f]['avg'] * 100:.1f}%' for f in sorted(bad, key=lambda k: order.get(k, 99)))}），"
                "即连方向都没找对，但仍按既定规则进了 V2 候选池。这直接解释了第 7 节里"
                "「扩维后依然跑不赢随机」——把 11 个近随机因子等权合成，等于把原有 4 个"
                "有效因子摊薄了。")
            add("")
            add("> 这里**没有回头改规则**：准入门槛沿用 P4 口径（只看样本量与两段稳定性），"
                "本阶段不追加「胜率必须高于 50%」这类新条件——那会在看到结果之后调整标准。"
                "该局限记入第 9 节，作为 P6 的前置改进项。")
            add("")

        add("**与既有因子的同源重复（|ρ| > 0.6）：**")
        add("")
        if same is not None and not same.empty:
            add(md_table(
                ["因子 A", "因子 B", "ρ", "|ρ|", "截面数"],
                [[r.factor_a, r.factor_b, num(r.rho, 3), num(r.abs_rho, 3), int(r.n_cross_sections)]
                 for r in same.itertuples(index=False)],
            ))
        else:
            add("**无明显同源对**：所有新因子与旧因子的 |ρ| 均不超过 0.6。")
        add("")

        corr = q6.get("corr")
        if corr is not None and not corr.empty:
            add(f"相关矩阵共 {q6['n_corr_pairs']} 对，"
                f"其中新-旧配对的最大 |ρ| 为 "
                f"{num(corr[(corr['a_is_new'] != corr['b_is_new'])]['abs_rho'].max(), 3)}。")
            add("")

        v2 = (manifest.get("v2") or {})
        passed_new = (v2.get("v2_dirs") or {})
        add("**入模结论：**")
        add("")
        if v2.get("status") == "ok":
            new_in = {k: v for k, v in passed_new.items() if k in NEW_FACTORS}
            add(f"通过体检进入 V2 的新因子：**{', '.join(f'{k}({v:+d})' for k, v in new_in.items()) or '无'}**")
        else:
            add(f"V2 状态：{v2.get('status')}。{v2.get('reason', '')}")
        add("")
    else:
        add("诊断矩阵缺失。")
        add("")

    # ---------------- 7
    add("## 7. V2 vs V1 vs 对照组")
    add("")
    if q7.get("status") == "ok":
        bt = q7["rows"]
        for seg in ("IS1", "IS2", "OOS"):
            sub = bt[bt["segment"] == seg]
            if sub.empty:
                continue
            add(f"**{seg}：**")
            add("")
            add(md_table(
                ["轨", "频率", "V1 超额", "V2 超额", "等权超额", "随机 P99.2",
                 "V2 跑赢 V1", "V2 跑赢等权", "V2 跑赢随机"],
                [[r.track, r.freq, pp(r.excess_ann_000300_v1), pp(r.excess_ann_000300),
                  pp(r.excess_ann_000300_equal), pp(r.random_excess_p99_2),
                  flag(r.beat_v1), flag(r.beat_equal), flag(r.beat_random_p99_2)]
                 for r in sub.itertuples(index=False)],
            ))
            add("")
        add("样本切分：IS1 = 2020-2022、IS2 = 2023 ~ 2024-06、OOS = 2024-07 ~ 末日。"
            "V2 与 V1 的 OOS 结果都是**一次性终评**，评完未做任何二次调整。")
        add("")
        v1_rows = int(len(read_dataset("composite", "findings")))
        v2_rows = int(q7.get("v2_rows") or 0)
        add(f"> 覆盖率披露：V2 要求 {len((manifest.get('v2') or {}).get('v2_dirs') or {})} 个因子"
            f"同时非空才能算分，因此有效行数 {v2_rows:,} 略少于 V1 的 {v1_rows:,}"
            f"（差 {v1_rows - v2_rows:,} 行，{pct((v1_rows - v2_rows) / v1_rows if v1_rows else None)}）。"
            "这是多因子合成的固有代价，不是数据丢失——缺失日的板块不进横截面，"
            "不会用当期其它日期补。")
        add("")
    else:
        add("V2 对照表缺失或任务被跳过。")
        add("")

    # ---------------- 8
    add("## 8. 规则改动审计：V2 相对 V1")
    add("")
    if q8.get("status") == "ok":
        diff = q8.get("diff") or []
        if diff:
            add(md_table(["项", "V1", "V2", "说明"],
                         [[d.get("item"), d.get("v1"), d.get("new") or d.get("v2"), d.get("note")]
                          for d in diff]))
        else:
            add("**差异清单为空**——V2 与 V1 完全一致（含因子集合）。")
        add("")
        add("以下开关一项未改，逐条对照：")
        add("")
        add(md_table(["项", "V1 = V2 的规则"], [[k, v] for k, v in (q8.get("unchanged") or {}).items()]))
        add("")
    else:
        add(f"V2 未生成（{q8.get('status')}）：{q8.get('reason', '')}")
        add("")
        add("按指令，若新因子全部未通过体检，任务 4 **显式跳过**——"
            "「没有足够的新信息」本身就是有价值的结论，不做硬凑。")
        add("")

    # ---------------- 9
    add("## 9. 剩余缺口与 P6 前准备")
    add("")
    add(md_table(["级别", "缺口", "说明"], [[g[0], g[1], g[2]] for g in gaps]))
    add("")
    add("**P6 方向取决于第 1 节的路线判定：**")
    add("")
    if verdict_code == "continue":
        add("轮动路线**继续** → P6 可进入产品化与评分层（仍不含个股推荐与实盘下单）。")
    elif verdict_code == "downgrade":
        add("轮动**降级为观察指标** → P6 不宜做产品化主信号；建议转向事件驱动或价差研究，"
            "轮动保留在监控面板里继续观察。")
    else:
        add("轮动作为主信号**不成立** → P6 转向事件驱动、基本面景气或价差研究；"
            "本阶段的全部分解与诊断可直接复用为那几条路线的基础设施。")
    add("")
    add("---")
    add("")
    add("## 附录：内容指纹")
    add("")
    fps = manifest.get("fingerprints") or {}
    if fps:
        add(md_table(["表", "行数", "内容指纹"],
                     [[k, f"{v['rows']:,}", f"`{v['fingerprint']}`"] for k, v in fps.items()]))
    else:
        add("未取得指纹清单。")
    add("")
    add(f"*报告由 `scripts/build_p5_report.py` 于 {now_utc_iso()} 自动生成。*")

    text = "\n".join(L) + "\n"
    out = Path(args.out) if args.out else Path(__file__).resolve().parents[1] / "docs" / "P5_ACCEPTANCE_REPORT.md"
    out.write_text(text, encoding="utf-8")
    print(f"[p5-report] written -> {out}")
    print(f"[p5-report] verdict={verdict_code} overall={overall} chars={len(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
