"""P7 交接#2：更正公告取数专项补验。

P6 的「同一 end_date 取 f_ann_date ≤ t 的最新版本」此前只写在 DESIGN 文字里，
没有独立验证。本脚本抽出**真实存在多次公告**的报告期，验证三件事：

1. 在两次公告之间的日期 t，系统取的是**当时可见的旧版本**，不是后来的更正版；
2. 在第二次公告之后，系统才切到更正版；
3. 给出「若直接用最终版本回溯」的对照值，量化前视偏差。

结果写 ``data/findings/p7_pit_correction_check.json``，并摘录进 ``docs/P7_DESIGN.md``。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402

from _bootstrap import bootstrap  # noqa: E402

from app.db.lake import layer_dir, read_dataset  # noqa: E402
from app.research.fundamental import resolve_pit  # noqa: E402

TOP_N = 2


def find_candidates() -> pd.DataFrame:
    inc = read_dataset("fin_income", "normalized", date_col="end_date")
    if inc.empty:
        return pd.DataFrame()
    inc = inc.copy()
    inc["ann"] = inc["f_ann_date"].where(inc["f_ann_date"].notna(), inc["ann_date"])
    inc["revenue"] = pd.to_numeric(inc["revenue"], errors="coerce")
    inc = inc[inc["ann"].notna() & inc["revenue"].notna()]
    inc = inc[(inc["ann"] >= "2021-01-01") & (inc["ann"] <= "2025-12-31")]
    inc = inc.drop_duplicates(["ts_code", "end_date", "ann"], keep="last")

    # 每个 (票, 报告期) 的首次公告日：{code: [(end_date, first_ann), ...]}
    fa = inc.groupby(["ts_code", "end_date"], observed=True)["ann"].min()
    first_by_code: dict[str, list[tuple[str, str]]] = {}
    for (code, end), ann in fa.items():
        first_by_code.setdefault(code, []).append((str(end), str(ann)))
    for code in first_by_code:
        first_by_code[code].sort()

    rows = []
    for (code, end), sub in inc.groupby(["ts_code", "end_date"], observed=True):
        sub = sub.sort_values("ann")
        if len(sub) < 2:
            continue
        first, last = sub.iloc[0], sub.iloc[-1]
        if float(first["revenue"]) == float(last["revenue"]):
            continue  # 更正未改变营收，验证不出区分力
        gap = (float(last["revenue"]) / float(first["revenue"]) - 1.0) * 100.0
        # 剔除疑似单位错误（量级跳变 >1000%），那不是「更正」而是数据瑕疵
        if abs(gap) > 1000:
            continue
        # 关键筛选：更正必须发生在「更新的报告期首次公告」之前。
        # 否则在两次公告之间，当期已经是更新的报告期，隔离验证失去意义。
        later_anns = [a for (e, a) in first_by_code.get(code, []) if e > str(end)]
        if later_anns and str(last["ann"]) >= min(later_anns):
            continue
        rows.append({
            "ts_code": code,
            "end_date": str(end),
            "ann_first": str(first["ann"]),
            "ann_last": str(last["ann"]),
            "rev_first": float(first["revenue"]),
            "rev_last": float(last["revenue"]),
            "rev_gap_pct": (float(last["revenue"]) / float(first["revenue"]) - 1.0) * 100.0,
            "n_versions": int(len(sub)),
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # 挑差异最明显的两例：更正幅度大，最容易暴露「取错版本」
    df["abs_gap"] = df["rev_gap_pct"].abs()
    return df.sort_values("abs_gap", ascending=False).head(TOP_N).reset_index(drop=True)


def check_one(cand: dict[str, Any]) -> dict[str, Any]:
    """在两次公告之间取一个交易日，验证系统取的是旧版本。"""
    inc = read_dataset("fin_income", "normalized", date_col="end_date")
    inc = inc.copy()
    inc["ann"] = inc["f_ann_date"].where(inc["f_ann_date"].notna(), inc["ann_date"])
    inc["revenue"] = pd.to_numeric(inc["revenue"], errors="coerce")
    ver = inc[inc["ts_code"] == cand["ts_code"]][["ts_code", "end_date", "ann", "revenue"]].dropna()

    t_between = (
        pd.Timestamp(cand["ann_first"]) + (pd.Timestamp(cand["ann_last"]) - pd.Timestamp(cand["ann_first"])) / 2
    ).strftime("%Y-%m-%d")
    t_after = (pd.Timestamp(cand["ann_last"]) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")

    grid = pd.DataFrame({"ts_code": [cand["ts_code"], cand["ts_code"]],
                         "trade_date": [t_between, t_after]})

    # (a) 全量解析：可能因为更新的报告期已披露而显示新期（这是正确行为）
    got = resolve_pit(ver, grid, value_cols=["revenue"]).sort_values("trade_date")
    val_between = float(got.iloc[0]["revenue"])
    val_after = float(got.iloc[1]["revenue"])

    # (b) 隔离到该报告期：只保留这一个 end_date 的版本，单独验证「更正规则」本身
    ver_iso = ver[ver["end_date"] == cand["end_date"]]
    got_iso = resolve_pit(ver_iso, grid, value_cols=["revenue"]).sort_values("trade_date")
    iso_between = float(got_iso.iloc[0]["revenue"])
    iso_after = float(got_iso.iloc[1]["revenue"])

    return {
        **cand,
        "t_between": t_between,
        "t_after": t_after,
        "system_at_between": val_between,
        "system_at_after": val_after,
        # 判定
        "iso_at_between": iso_between,
        "iso_at_after": iso_after,
        # 隔离口径下：两次公告之间必须是旧版，更正后必须是新版
        "between_uses_old_version": bool(abs(iso_between - cand["rev_first"]) < 1e-6),
        "between_uses_future_version": bool(abs(iso_between - cand["rev_last"]) < 1e-6),
        "after_uses_new_version": bool(abs(iso_after - cand["rev_last"]) < 1e-6),
        # 若用最终版本回溯，会偏差多少
        "lookahead_bias_pct": (cand["rev_last"] - cand["rev_first"]) / cand["rev_first"] * 100.0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="更正公告取数专项补验")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    bootstrap()
    cands = find_candidates()
    if cands.empty:
        print("[pit] 未找到可用于验证的更正公告样本")
        return 1

    checks = [check_one(c) for c in cands.to_dict("records")]
    payload = {
        "generated_at": pd.Timestamp.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rule": "同一 end_date 取 f_ann_date <= t 中最新的一条（更正后版本）；"
                "但仍以「截至 t 已公告的最新报告期」为前提",
        "checks": checks,
        "all_between_use_old": all(c["between_uses_old_version"] for c in checks),
        "all_after_use_new": all(c["after_uses_new_version"] for c in checks),
    }
    out = Path(args.out) if args.out else layer_dir("findings") / "p7_pit_correction_check.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    for c in checks:
        print(f"[pit] {c['ts_code']} {c['end_date']} 版本 {c['n_versions']} 次  "
              f"首告 {c['ann_first']} 更正 {c['ann_last']}")
        print(f"      营收 {c['rev_first']:,.0f} -> {c['rev_last']:,.0f} "
              f"（{c['lookahead_bias_pct']:+.2f}%）")
        print(f"      隔离该报告期：t={c['t_between']} 取值 {c['iso_at_between']:,.0f} "
              f"取旧版={c['between_uses_old_version']} 取未来版={c['between_uses_future_version']}")
        print(f"      隔离该报告期：t={c['t_after']} 取值 {c['iso_at_after']:,.0f} "
              f"取新版={c['after_uses_new_version']}")
        print(f"      全景解析：t={c['t_between']} 取值 {c['system_at_between']:,.0f}"
              "（若已披露更新报告期，显示新期属正确行为）")
    print(f"[pit] 全部两次公告之间取旧版: {payload['all_between_use_old']}")
    print(f"[pit] 全部更正后取新版: {payload['all_after_use_new']}")
    print(f"[pit] -> {out}")
    return 0 if payload["all_between_use_old"] and payload["all_after_use_new"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
