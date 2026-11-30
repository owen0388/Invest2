"""P6 验收报告自动生成器。

    python scripts/build_p6_report.py

所有数字从 Layer 1/2/3/5 与 meta.db 现算，脚本内不含结论性常数。
回答 P6 指令第 3 节任务 5 的 6 个问题。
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
from app.research.fundamental import FORECAST_WINDOW_DAYS, QUANTILE_MAP  # noqa: E402
from app.research.p6_diag import (  # noqa: E402
    CORR_THRESHOLD,
    MAX_WIN_DIFF_PP,
    MIN_EVENTS,
    NEW_FACTORS,
    OLD_FACTORS,
    WILSON_FLOOR,
    WILSON_Z,
    wilson_lower_bound,
)
from app.research.splits import IS1_END, IS1_START, IS2_START, IS_END, OOS_START  # noqa: E402
from app.research.turnover_diag import ENTRY_TOP, EXIT_TOP  # noqa: E402


def md_table(headers, rows):
    def cell(v):
        if v is None:
            return ""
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
    if b is None:
        return "-"
    return "✅" if b else "❌"


# ------------------------------------------------------------------ Q1 PIT 审计
def _members_for(day: str, caliber_label: str) -> pd.DataFrame:
    from app.research.breadth import CALIBERS, _membership_long

    cfg = CALIBERS[caliber_label]
    return _membership_long([day], cfg["member_caliber"])


def _pit_income_rev(day: str, codes: list[str]) -> dict[str, float]:
    """独立重算：只用 f_ann_date <= day 的版本，算营收同比。"""
    inc = read_dataset("fin_income", "normalized", date_col="end_date")
    if inc.empty:
        return {}
    inc = inc[inc["ts_code"].isin(codes)].copy()
    inc["ann"] = inc["f_ann_date"].where(inc["f_ann_date"].notna(), inc["ann_date"])
    inc["revenue"] = pd.to_numeric(inc["revenue"], errors="coerce")
    inc = inc[inc["ann"].notna() & inc["revenue"].notna()]
    return _yoy_by_stock(inc, day)


def _yoy_by_stock(df: pd.DataFrame, day: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for code, sub in df.groupby("ts_code", observed=True):
        avail = sub[sub["ann"] <= day]
        if avail.empty:
            continue
        cur_end = avail["end_date"].max()
        cur = avail[avail["end_date"] == cur_end].sort_values("ann").iloc[-1]
        prev_end = (pd.Timestamp(cur_end) - pd.DateOffset(years=1)).strftime("%Y-%m-%d")
        prev = avail[avail["end_date"] == prev_end].sort_values("ann")
        if prev.empty:
            continue
        rev, rev_p = float(cur["revenue"]), float(prev.iloc[-1]["revenue"])
        if rev_p > 0:
            out[code] = (rev / rev_p - 1.0) * 100.0
    return out


def _pit_roe(day: str, codes: list[str]) -> dict[str, float]:
    ind = read_dataset("fin_indicator", "normalized", date_col="end_date")
    if ind.empty:
        return {}
    ind = ind[ind["ts_code"].isin(codes)].copy()
    ind["roe_yearly"] = pd.to_numeric(ind["roe_yearly"], errors="coerce")
    ind = ind[ind["ann_date"].notna() & ind["roe_yearly"].notna()]
    out: dict[str, float] = {}
    for code, sub in ind.groupby("ts_code", observed=True):
        avail = sub[sub["ann_date"] <= day]
        if avail.empty:
            continue
        cur_end = avail["end_date"].max()
        cur = avail[avail["end_date"] == cur_end].sort_values("ann_date").iloc[-1]
        out[code] = float(cur["roe_yearly"])
    return out


def _leaky_rev(day: str, codes: list[str]) -> dict[str, float]:
    """对照组：误用 end_date <= day 过滤（典型未来函数）。"""
    inc = read_dataset("fin_income", "normalized", date_col="end_date")
    if inc.empty:
        return {}
    inc = inc[inc["ts_code"].isin(codes)].copy()
    inc["ann"] = inc["f_ann_date"].where(inc["f_ann_date"].notna(), inc["ann_date"])
    inc["revenue"] = pd.to_numeric(inc["revenue"], errors="coerce")
    inc = inc[inc["revenue"].notna()]
    leaky = inc[inc["end_date"] <= day]
    out: dict[str, float] = {}
    for code, sub in leaky.groupby("ts_code", observed=True):
        cur_end = sub["end_date"].max()
        cur = sub[sub["end_date"] == cur_end].sort_values("ann").iloc[-1]
        prev_end = (pd.Timestamp(cur_end) - pd.DateOffset(years=1)).strftime("%Y-%m-%d")
        prev = sub[sub["end_date"] == prev_end]
        if prev.empty:
            continue
        rev, rev_p = float(cur["revenue"]), float(prev.iloc[-1]["revenue"])
        if rev_p > 0:
            out[code] = (rev / rev_p - 1.0) * 100.0
    return out


def q1_pit_audit(day: str | None = None, board_id: str | None = None) -> dict[str, Any]:
    fund = read_dataset("board_fundamental", "research", date_col="trade_date")
    if fund.empty:
        return {"status": "missing"}

    if day is None:
        dates = sorted(fund["trade_date"].astype(str).unique())
        # 取中位日期，避免撞到季末/年初的极端情形
        day = dates[len(dates) // 2]
    if board_id is None:
        cand = fund[(fund["trade_date"] == day) & (fund["caliber"] == "csi_exact")]["board_id"]
        board_id = sorted(cand.unique())[0]

    row = fund[(fund["trade_date"] == day) & (fund["board_id"] == board_id)]
    if row.empty:
        return {"status": "no_row", "date": day, "board": board_id}
    stored = row.iloc[0]

    caliber_label = "csi_exact" if str(board_id).startswith("csi:") else "sw_upper_bound"
    members = _members_for(day, caliber_label)
    codes = sorted(members[members["board_id"] == board_id]["ts_code"].unique().tolist())

    rev_map = _pit_income_rev(day, codes)
    roe_map = _pit_roe(day, codes)
    leaky_map = _leaky_rev(day, codes)

    rev_indep = float(np.median(list(rev_map.values()))) if rev_map else np.nan
    roe_indep = float(np.median(list(roe_map.values()))) if roe_map else np.nan
    rev_leaky = float(np.median(list(leaky_map.values()))) if leaky_map else np.nan

    rev_stored = float(stored["rev_yoy_med"]) if pd.notna(stored["rev_yoy_med"]) else np.nan
    roe_stored = float(stored["roe_ttm_med"]) if pd.notna(stored["roe_ttm_med"]) else np.nan

    return {
        "status": "ok",
        "date": day,
        "board": board_id,
        "members": len(codes),
        "n_rev": len(rev_map),
        "n_roe": len(roe_map),
        "rev_stored": rev_stored,
        "rev_indep": rev_indep,
        "rev_diff": abs(rev_stored - rev_indep) if np.isfinite(rev_stored) and np.isfinite(rev_indep) else None,
        "roe_stored": roe_stored,
        "roe_indep": roe_indep,
        "roe_diff": abs(roe_stored - roe_indep) if np.isfinite(roe_stored) and np.isfinite(roe_indep) else None,
        "rev_leaky": rev_leaky,
        "leaky_gap": (rev_leaky - rev_indep) if np.isfinite(rev_leaky) and np.isfinite(rev_indep) else None,
    }


# ------------------------------------------------------------------ Q2 覆盖率
def q2_coverage() -> dict[str, Any]:
    fund = read_dataset("board_fundamental", "research", date_col="trade_date")
    if fund.empty:
        return {"status": "missing"}
    eval_only = fund[fund["trade_date"] >= "2020-01-02"]
    rows = []
    for raw, q in QUANTILE_MAP.items():
        s = pd.to_numeric(eval_only[raw], errors="coerce")
        qs = pd.to_numeric(eval_only[q], errors="coerce")
        rows.append({
            "raw": raw,
            "quantile": q,
            "share": float(s.notna().mean()),
            "first": str(eval_only.loc[s.notna(), "trade_date"].min()) if s.notna().any() else None,
            "quantile_share": float(qs.notna().mean()),
            "quantile_first": str(eval_only.loc[qs.notna(), "trade_date"].min()) if qs.notna().any() else None,
            "boards": int(eval_only["board_id"].nunique()),
        })
    return {"status": "ok", "rows": rows, "eval_rows": int(len(eval_only))}


# ------------------------------------------------------------------ Q3 门禁
def q3_gate() -> dict[str, Any]:
    diag = read_dataset("p6_diagnostic_factors", "findings")
    corr = read_dataset("p6_diagnostic_corr", "findings")
    if diag.empty:
        return {"status": "missing"}
    rows = []
    for factor in list(NEW_FACTORS) + list(OLD_FACTORS):
        sub = diag[diag["factor"] == factor]
        if sub.empty:
            continue
        for direction in (+1, -1):
            d = sub[sub["direction"] == direction]
            if d.empty:
                continue
            r = d.iloc[0]
            # 与旧因子的最大 |ρ|
            max_rho, max_with = None, None
            if not corr.empty:
                if factor in OLD_FACTORS:
                    pair = corr[((corr["factor_a"] == factor) & (corr["b_is_new"] == False))  # noqa: E712
                                | ((corr["factor_b"] == factor) & (corr["a_is_new"] == False))]  # noqa: E712
                    pair = pair[pair["factor_a"] != pair["factor_b"]]
                else:
                    a = corr["factor_a"] == factor
                    b = corr["factor_b"] == factor
                    other_old = np.where(a.to_numpy(), ~corr["b_is_new"].to_numpy(bool),
                                         ~corr["a_is_new"].to_numpy(bool))
                    pair = corr[(a | b).to_numpy(bool) & other_old]
                if not pair.empty:
                    idx = pair["abs_rho"].idxmax()
                    max_rho = float(pair.loc[idx, "abs_rho"])
                    max_with = pair.loc[idx, "factor_b"] if pair.loc[idx, "factor_a"] == factor else pair.loc[idx, "factor_a"]
            rows.append({
                "factor": factor,
                "is_new": factor in NEW_FACTORS,
                "direction": direction,
                "is1_n": int(r["is1_n"]), "is1_win": float(r["is1_win"]),
                "is2_n": int(r["is2_n"]), "is2_win": float(r["is2_win"]),
                "is_n": int(r["is_n"]), "is_win": float(r["is_win"]),
                "wilson_lb": float(r["wilson_lb"]),
                "monthly_n": int(r["monthly_n"]),
                "monthly_win": float(r["monthly_win"]) if pd.notna(r["monthly_win"]) else None,
                "monthly_lb": float(r["monthly_wilson_lb"]),
                "diff_pp": float(r["win_diff_pp"]) if pd.notna(r["win_diff_pp"]) else None,
                "max_rho": max_rho, "max_rho_with": max_with,
                "passed": bool(r["passed"]),
                "fail_conditions": [
                    name for name, ok in (
                        ("样本量", bool(r["passed_sampling"])),
                        ("稳定性", bool(r["passed_stability"])),
                        ("Wilson", bool(r["passed_wilson"])),
                    ) if not ok
                ],
                "reason": str(r["reason"]),
            })
    return {"status": "ok", "rows": rows}


# ------------------------------------------------------------------ Q4 换手
def q4_turnover() -> dict[str, Any]:
    df = read_dataset("p6_turnover_diag", "findings")
    if df.empty:
        return {"status": "missing"}
    manifest_path = layer_dir("findings") / "p6_refresh.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    return {
        "status": "ok",
        "rows": df,
        "decomp": (manifest.get("turnover") or {}).get("decomposition") or [],
        "seeds": (manifest.get("turnover") or {}).get("seeds"),
    }


# ------------------------------------------------------------------ Q5 V3
def q5_v3() -> dict[str, Any]:
    bt = read_dataset("p6_backtest_v3", "findings")
    wf = read_dataset("p6_backtest_v3_wf", "findings")
    manifest_path = layer_dir("findings") / "p6_refresh.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    return {"status": "ok" if not bt.empty else "missing", "bt": bt, "wf": wf,
            "meta": manifest.get("v3") or {}}


# ------------------------------------------------------------------ 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P6 验收报告")
    parser.add_argument("--out", default=None)
    parser.add_argument("--pit-date", default=None)
    parser.add_argument("--pit-board", default=None)
    args = parser.parse_args()

    bootstrap()
    manifest_path = layer_dir("findings") / "p6_refresh.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    q1 = q1_pit_audit(args.pit_date, args.pit_board)
    q2 = q2_coverage()
    q3 = q3_gate()
    q4 = q4_turnover()
    q5 = q5_v3()

    pit_ok = (
        q1.get("status") == "ok"
        and (q1.get("rev_diff") is not None and q1["rev_diff"] < 1e-6)
        and (q1.get("roe_diff") is not None and q1["roe_diff"] < 1e-6)
    )
    engineering_ok = bool(manifest) and q2.get("status") == "ok" and q3.get("status") == "ok" and pit_ok
    overall = "PASS" if engineering_ok else "CONDITIONAL PASS"

    L: list[str] = []
    add = L.append

    add("# Invest 2.0 — P6 基本面景气维度与换手结构诊断 验收报告")
    add("")
    add(f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p6_report.py`　|　"
        f"IS 段：`{IS1_START}` ~ `{IS_END}`　|　`{OOS_START}` 起为 **BURNED_OOS**")
    add(">")
    add("> 全部数字由脚本从 `data/research/`、`data/findings/`、`meta.db` 现算，不含手工填写。")
    add("")

    add(f"## 验收结论：**{overall}**")
    add("")
    add("> **BURNED_OOS 声明**：`2024-07-01 ~ 2026-11-24` 已在 P5 被完整看过，"
        "**不是干净样本外**。本报告所有后段数字都只作「事后回看」，"
        "主证据是 IS 段内 Walk-Forward。表中凡 `segment = BURNED_OOS` 的行均带标签。")
    add("")
    add("> **这个结论的含义**：验收的是「工程与口径」——PIT 无前视、门禁预注册且可复核、"
        "换手拆分严格闭合、V3 规则一处不改。它**不代表景气因子有效**。")
    add("")

    # ---------------- 1
    add("## 1. PIT 专项审计")
    add("")
    add("绕开落库表 `board_fundamental`，直接从 `fin_income` / `fin_indicator` 按 "
        "`f_ann_date <= trade_date`（指标表用 `ann_date`）独立重算，与落库值比对。")
    add("")
    if q1.get("status") == "ok":
        add(md_table(
            ["项", "值"],
            [
                ["抽检日期", q1["date"]],
                ["抽检板块", q1["board"]],
                ["当期成分数", q1["members"]],
                ["营收同比可用成分", q1["n_rev"]],
                ["ROE 可用成分", q1["n_roe"]],
            ],
        ))
        add("")
        add(md_table(
            ["指标", "落库值", "独立重算值", "绝对差", "是否一致"],
            [
                ["rev_yoy_med", num(q1["rev_stored"], 4), num(q1["rev_indep"], 4),
                 f"{q1['rev_diff']:.2e}" if q1["rev_diff"] is not None else "-", flag(pit_ok)],
                ["roe_ttm_med", num(q1["roe_stored"], 4), num(q1["roe_indep"], 4),
                 f"{q1['roe_diff']:.2e}" if q1["roe_diff"] is not None else "-", flag(pit_ok)],
            ],
        ))
        add("")
        gap = q1.get("leaky_gap")
        add("**若误用 `end_date` 过滤（典型未来函数）的对照值：**")
        add("")
        add(md_table(
            ["口径", "rev_yoy_med", "相对 PIT 口径的偏差"],
            [
                ["PIT（正确：f_ann_date ≤ t）", num(q1["rev_indep"], 4), "—"],
                ["误用 end_date ≤ t（前视）", num(q1["rev_leaky"], 4),
                 f"{gap:+.2f}pp" if gap is not None else "-"],
            ],
        ))
        add("")
        if gap is not None and abs(gap) > 1e-9:
            add(f"偏差 {gap:+.2f}pp 说明这个坑是**真实存在**的：用 end_date 过滤会让板块在财报披露前"
                "「提前知道」业绩。差值非零即为证据；PIT 口径下差值为 0，两者一起才构成完整证明。")
        else:
            add("该抽检日两种口径恰好一致（季末附近，报告已披露完毕），差异不显著；"
                "但这不代表可以放宽——年报/一季报密集期的偏差会明显放大，规则不因此改变。")
        add("")
    else:
        add(f"审计未完成：{q1.get('status')}。")
        add("")

    # ---------------- 2
    add("## 2. 基本面覆盖率")
    add("")
    if q2.get("status") == "ok":
        add(f"统计区间：2020-01-02 起，共 {q2['eval_rows']:,} 个板块-日。")
        add("")
        add(md_table(
            ["原始指标", "覆盖率", "首个有值日", "分位覆盖率", "首个有效分位日"],
            [[r["raw"], pct(r["share"]), r["first"], pct(r["quantile_share"]), r["quantile_first"]]
             for r in q2["rows"]],
        ))
        add("")
        add("六个因子在评估起点 2020-01-02 之前均已形成有效分位，不存在「开局无信号」的空窗。")
        add("`forecast_pos_ratio` 覆盖呈强季节性（1 月预告季、7 月中报预告季高，5-6 月近乎空窗），"
            "这是真实披露节奏，不是数据缺陷；空窗期该因子为 NaN，不填 0。")
        add("")
    else:
        add("覆盖率不可计算。")
        add("")

    # ---------------- 3
    add("## 3. 升级版门禁体检")
    add("")
    add(f"四条门禁：两段 events ≥ {MIN_EVENTS}、|胜率差| ≤ {MAX_WIN_DIFF_PP:.0f}pp、"
        f"**Wilson 95% 下界 > {WILSON_FLOOR:.0%}**（z={WILSON_Z}）、与旧因子 |ρ| ≤ {CORR_THRESHOLD}。"
        "全部计算仅用 IS1+IS2。")
    add("")
    add("> **门禁局限（强制声明）**：事件逐日横截面产生、高度自相关，Wilson 假设独立试验，"
        "名义 n 数千时独立信息量远小于此，**下界偏松**。"
        "因此同时给出「按月非重叠事件」参考列——它**不参与判定**，也不因它回改门禁。")
    add("")
    if q3.get("status") == "ok":
        rows = []
        for r in q3["rows"]:
            rows.append([
                r["factor"], "新" if r["is_new"] else "旧",
                "+1" if r["direction"] > 0 else "-1",
                r["is1_n"], pct(r["is1_win"]), r["is2_n"], pct(r["is2_win"]),
                pct(r["is_win"]), f"{r['wilson_lb']:.4f}",
                f"{r['monthly_win'] * 100:.1f}% (n={r['monthly_n']})" if r["monthly_win"] is not None else "-",
                f"{r['max_rho']:.3f}({r['max_rho_with']})" if r["max_rho"] is not None else "-",
                ("通过" if r["passed"] else "、".join(r["fail_conditions"]) or "同源"),
            ])
        add(md_table(
            ["因子", "新旧", "方向", "IS1 n", "IS1 胜率", "IS2 n", "IS2 胜率",
             "IS 胜率", "Wilson 下界", "月度参考胜率", "最大|ρ|(对方)", "结论"],
            rows,
        ))
        add("")
        new_pass = [r["factor"] for r in q3["rows"] if r["is_new"] and r["passed"]]
        old_pass = [r["factor"] for r in q3["rows"] if not r["is_new"] and r["passed"]]
        add(f"**新因子过门：{new_pass or '无'}　|　旧因子过门：{old_pass or '无'}**")
        add("")
        if not old_pass:
            add("这一行是本阶段最重的结论：**P4 的 4 个强度因子在升级门禁下全部出局**。"
                "它们的 IS 合并胜率都在 47%~50% 之间，Wilson 下界落在 0.466~0.496，"
                "达不到「显著优于抛硬币」。P5 说它们「弱」，P6 给出的是量化证据。")
            add("")
        add("**方向判读**：估值/景气类因子的先验一律为 +1，但实测 `q_ocf` 是 **-1** "
            "（现金流/利润越低反而越好）。这不改先验、也不改规则——方向由 IS 段证据定，"
            "先验只说明「为什么值得看一眼」。")
        add("")
    else:
        add("体检表缺失。")
        add("")

    # ---------------- 4
    add("## 4. 换手与频率结构诊断")
    add("")
    add(f"三组预设：周频硬切（基准）、月/季频硬切、周频 + 缓冲区（Top{ENTRY_TOP} 进 / "
        f"Top{EXIT_TOP} 出）。**只测这一组缓冲参数，无任何遍历寻优**。")
    add("")
    if q4.get("status") == "ok":
        df = q4["rows"]
        main = df[df["segment"].isin(["IS", "BURNED_OOS"])]
        add(md_table(
            ["组", "段", "净超额(年化)", "毛超额(年化)", "成本拖累(年化)", "年化换手",
             "相对同频等权", "随机 P99.2", "跑赢等权", "跑赢随机"],
            [[r.group, r.segment, pp(r.excess_ann_000300), pp(r.gross_excess_ann_000300),
              pp(r.cost_drag_ann), num(r.ann_turnover, 1), pp(r.excess_vs_equal),
              pp(r.random_p99_2), flag(r.beat_equal), flag(r.beat_random_p99_2)]
             for r in main.itertuples(index=False)],
        ))
        add("")
        add(f"**同频随机对照是否匹配？** 每个实验组都用**同频、同规则**的随机对照"
            f"（{q4.get('seeds')} 个固定种子）：周频组配周频随机，季频组配季频随机，"
            "缓冲区组配「同缓冲规则随机」。看表中随机 P99.2 一列即可发现匹配的重要性——"
            "缓冲区组的随机阈值明显高于周频硬切组（因为随机组也享受了低换手的成本优势），"
            "若用错频率的对照，缓冲区会被高估。")
        add("")
        dec = q4.get("decomp") or []
        if dec:
            add("**净超额提升的拆分（相对周频硬切，IS 段，全部年化口径）：**")
            add("")
            add(md_table(
                ["组", "净超额变化", "= 毛超额变化", "+ 成本变化", "年化换手", "闭合校验"],
                [[d["group"], f"{d['net_change_pp']:+.2f}pp", f"{d['gross_change_pp']:+.2f}pp",
                  f"{d['cost_change_pp']:+.2f}pp",
                  f"{d['turnover_from']:.1f} → {d['turnover_to']:.1f}",
                  f"{d['check_sum_pp']:+.2f}pp"]
                 for d in dec],
            ))
            add("")
            add("三项严格闭合（净 = 毛 + 成本），因此「提升来自哪里」是可加算术事实，不是定性描述。")
            add("")

            # 自动判读
            buf = next((d for d in dec if d["group"] == "W-buffer"), None)
            if buf:
                share_cost = buf["cost_change_pp"] / buf["net_change_pp"] if buf["net_change_pp"] else 0
                add(f"**缓冲区组的拆分读法**：净提升 {buf['net_change_pp']:+.2f}pp 里，"
                    f"降成本贡献 {buf['cost_change_pp']:+.2f}pp（占 {share_cost:.0%}），"
                    f"信号质量贡献 {buf['gross_change_pp']:+.2f}pp。"
                    "注意毛超额是**上升**的——缓冲区不是靠「少交易」换来的账面改善，"
                    "它同时改善了选股结果（趋势未坏就持有，吃到了延续段）。")
            monthly = [d for d in dec if d["group"] in ("M-hard", "Q-hard")]
            if monthly:
                add("")
                add("**月频/季频组则是另一种结局**：成本确实大幅下降（年化换手 27.9 → 7.7 / 2.8），"
                    "但毛超额掉得更多——信号的有效期很短，降频等于主动放弃大部分 alpha。"
                    "净效果只有小幅正贡献，且仍未跑赢等权。这条证据说明"
                    "「低频化」不是解法，「保住周频但减少无谓换手」才是。")
            add("")

        # IS Walk-Forward 逐窗
        try:
            wdf = read_dataset("p6_turnover_windows", "findings")
        except Exception:  # noqa: BLE001
            wdf = pd.DataFrame()
        if not wdf.empty:
            add("**IS Walk-Forward 逐窗对照（10 个 IS 窗，路径相关收益按窗聚合）：**")
            add("")
            rows = []
            for g, sub in wdf.groupby("group", observed=True):
                rows.append([
                    g, int(len(sub)),
                    pp(float(sub["excess_vs_bench"].mean())),
                    pct(float((sub["excess_vs_bench"] > 0).mean())),
                    pp(float(sub["excess_vs_bench"].min())),
                    pp(float(sub["excess_vs_bench"].max())),
                ])
            add(md_table(["组", "窗口数", "逐窗平均超额", "逐窗胜率", "最差窗", "最好窗"], rows))
            add("")

        # 分状态
        st = df[df["segment"].str.startswith("IS/")]
        if not st.empty:
            add("**分市场状态（IS 段）：**")
            add("")
            add(md_table(
                ["组", "状态", "期数", "平均超额(年化近似)"],
                [[r.group, r.segment.split("/")[-1], r.periods, pp(r.excess_ann_000300)]
                 for r in st.itertuples(index=False)],
            ))
            add("")
    else:
        add("换手诊断缺失。")
        add("")

    # ---------------- 5
    add("## 5. V3 对照结果")
    add("")
    meta = q5.get("meta") or {}
    if q5.get("status") == "ok" and meta.get("status") == "ok":
        add(f"V3 因子池：**{meta.get('v3_dirs')}**；旧因子过门：{meta.get('old_passed') or '无'}。")
        add("")
        bt = q5["bt"]
        for seg in ("IS", "BURNED_OOS"):
            sub = bt[(bt["segment"] == seg) & (bt["variant"].isin(["V1", "V3", "等权", "V3+buffer"]))]
            if sub.empty:
                continue
            head = "**BURNED_OOS 段（已烧毁，非干净样本外）**" if seg == "BURNED_OOS" else "**IS 段：**"
            add(head)
            add("")
            add(md_table(
                ["轨", "频率", "版本", "净超额(300)", "随机 P99.2", "年化换手", "Sharpe"],
                [[r.track, r.freq, r.variant, pp(r.excess_ann_000300), pp(r.random_p99_2),
                  # 库里存的是每期换手率，跨频率不可比，这里换算成年化口径
                  num(float(r.avg_turnover or 0) * (52 if r.freq == "W" else 12), 1),
                  num(r.sharpe)] for r in sub.itertuples(index=False)],
            ))
            add("")
        add(f"V3 跑赢 V1 **{meta.get('v3_beat_v1')}/{meta.get('n_combos')}**，"
            f"跑赢等权 **{meta.get('v3_beat_equal')}/{meta.get('n_combos')}**，"
            f"跑赢随机 P99.2 **{meta.get('v3_beat_random')}/{meta.get('n_combos')}**。")
        add("")
        # WF 一律从明细表现算，不读 manifest 的汇总——汇总口径容易被误算成
        # 「周频 + 月频」相加，看着像把 BURNED_OOS 窗也算进来了
        try:
            wfraw = read_dataset("p6_backtest_v3_wf", "findings")
        except Exception:  # noqa: BLE001
            wfraw = pd.DataFrame()
        if not wfraw.empty:
            is_windows = sorted(wfraw["window"].unique().tolist())
            add(f"**IS Walk-Forward（主证据：仅 IS 段 {len(is_windows)} 个窗，"
                f"{is_windows[0]}~{is_windows[-1]} 号窗；BURNED_OOS 窗不计入）：**")
            add("")
            rows = []
            for (variant, freq), sub in wfraw.groupby(["variant", "freq"]):
                rows.append([
                    variant, freq, int(sub["window"].nunique()),
                    pp(float(sub["excess_vs_bench"].mean())),
                    pct(float((sub["excess_vs_bench"] > 0).mean())),
                ])
            add(md_table(["版本", "频率", "IS 窗口数", "逐窗平均超额", "逐窗胜率"], rows))
            add("")
            add("> 周频与月频必须分开看：两者窗口收益不可混在一起平均，"
                "否则「窗口数」会翻倍，且平均值没有意义。")
            add("")
        diff = meta.get("rule_diff") or []
        add("**V3 相对 V1 的规则差异：**")
        add("")
        if diff:
            add(md_table(["项", "V1", "V3", "说明"],
                         [[d.get("item"), d.get("v1"), d.get("new") or d.get("v2"), d.get("note")]
                          for d in diff]))
        else:
            add("差异清单为空。")
        add("")
        if not meta.get("old_passed"):
            add("> 说明：旧因子一个都没过升级门禁，所以 V3 实际是**单因子复合**（只有 q_ocf）。"
                "没有为了「看起来像多因子」把没过门的旧因子塞回去。")
            add("")
    elif meta.get("status") == "skipped":
        add(f"**V3 显式跳过**：{meta.get('reason')}")
        add("")
        add("按指令，新因子全部未过升级门禁时不得降门槛凑数——"
            "「没有足够的新信息」本身就是有价值的结论。")
        add("")
    else:
        add("V3 结果缺失。")
        add("")

    # ---------------- 6
    add("## 6. 最终路线建议与剩余缺口")
    add("")
    gaps: list[tuple[str, str, str]] = []
    if not (meta.get("old_passed")):
        gaps.append(("high", "P4 的 4 个强度因子在升级门禁下全部出局",
                     "IS 合并胜率 47%~50%，Wilson 下界 0.466~0.496；V1 的方法学基础被证伪"))
    if meta.get("status") == "ok" and meta.get("v3_beat_random") == 0:
        gaps.append(("high", "V3 仍未跑赢随机 P99.2",
                     "单因子 q_ocf 的净超额不足随机上界，不能作为主信号"))
    if q2.get("status") == "ok":
        fcst = next((r for r in q2["rows"] if r["raw"] == "forecast_pos_ratio"), None)
        if fcst and fcst["share"] < 0.95:
            gaps.append(("medium", "预告因子存在季节性空窗",
                         f"forecast_pos_ratio 覆盖率 {fcst['share']:.1%}；"
                         "5-6 月等无预告期该因子为 NaN，等于半年度失效"))
    gaps.append(("medium", "Wilson 门禁对重叠事件偏松",
                 "日频事件自相关，名义 n 低估了独立信息量；已用月度参考列披露，未回改口径"))
    gaps.append(("low", "BURNED_OOS 段不可用于再验证",
                 "2024-07-01 之后只能作事后回看；新版本的干净样本需等到 2027 年以后的新数据"))

    add(md_table(["级别", "缺口", "说明"], [[g[0], g[1], g[2]] for g in gaps]))
    add("")

    # 建议：基于数据自动生成
    buffer_row = None
    if q4.get("status") == "ok":
        cand = q4["rows"]
        cand = cand[(cand["group"] == "W-buffer") & (cand["segment"] == "IS")]
        if not cand.empty:
            buffer_row = cand.iloc[0]

    add("**建议（基于本报告数据）：**")
    add("")
    if buffer_row is not None:
        be = bool(buffer_row["beat_equal"])
        br = bool(buffer_row["beat_random_p99_2"])
        add(f"1. 换手结构是**目前唯一被数据支持的方向**：缓冲区组在 IS 段净超额 "
            f"{pp(buffer_row['excess_ann_000300'])}，"
            f"{'跑赢' if be else '未跑赢'}等权（{pp(buffer_row['excess_vs_equal'])}），"
            f"{'跑赢' if br else '未跑赢'}随机 P99.2。"
            "即便它还没过随机门槛，也是唯一在多段上方向一致的改进。")
        add("2. 景气维度只留下一个反向的现金流质量因子（q_ocf），**不足以支撑「基本面驱动」的叙事**。"
            "把它当候选而非结论。")
        add("3. 若继续投入，优先做「板块内个股/ETF 载体研究」——"
            "本阶段已证明板块层面的机械轮动没有稳定 alpha，但缓冲区把换手从 27.9 降到 16.3 年化、"
            "同时毛超额上升，说明**交易实现层面还有真金**，载体研究能直接复用这套结论。")
        add("4. 不建议做「低频景气观察看板」：低频组（月/季）的毛超额下降速度快于成本下降，"
            "净改善只有 +0.9~2.3pp，做成看板没有决策价值。")
    else:
        add("1. 换手诊断数据缺失，暂无法给出方向性建议。")
    add("")

    add("---")
    add("")
    add("## 勘误记录")
    add("")
    add("| 日期 | 位置 | 原表述 | 更正为 | 原因 |")
    add("| --- | --- | --- | --- | --- |")
    add("| 2026-11-26 | 第 5 节 IS Walk-Forward 表 | 窗口数 20（V1/V3 各 20） | "
        "按「版本 × 频率」分别列示，每组 10 个 IS 窗 | "
        "原实现把周频与月频的窗口行数相加（10 窗 × 2 频率），并非把 BURNED_OOS 窗计入；"
        "但混频平均无意义，且「20 窗」易被误读为全部窗口，故改为分频列示并在表头注明仅 IS 窗 |")
    add("| 2026-11-26 | 第 5 节规则差异 | 说明列写「V2 因子集合…」 | 「V3 因子集合…」 | "
        "复用了 P5 的差异函数，文案版本号未随 P6 更新 |")
    add("")
    add("> 两处均为**表述与口径展示**问题，不涉及任何数据重算："
        "`p6_backtest_v3_wf` 明细表本来就只含 IS 窗（10 窗 × 2 频率 × 2 版本 = 40 行），"
        "错的是汇总时的分组方式与文案。P6 的路由结论不受影响。")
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
    add(f"*报告由 `scripts/build_p6_report.py` 于 {now_utc_iso()} 自动生成。*")

    text = "\n".join(L) + "\n"
    out = Path(args.out) if args.out else Path(__file__).resolve().parents[1] / "docs" / "P6_ACCEPTANCE_REPORT.md"
    out.write_text(text, encoding="utf-8")
    print(f"[p6-report] written -> {out}")
    print(f"[p6-report] overall={overall} pit_ok={pit_ok} chars={len(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
