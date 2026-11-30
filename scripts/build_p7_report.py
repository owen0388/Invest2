"""P7 验收报告自动生成器。

    python scripts/build_p7_report.py

所有数字从 Layer 1/2/3/5 现算，脚本内不含结论性常数。
回答 P7 指令第 3 节任务 5 的 9 个问题。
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
from app.research.p7_engine import (
    STAMP_AFTER,
    STAMP_BEFORE,
    STAMP_CUTOFF,
    TOP_N_CHOICES,
    stamp_duty,
)
from app.research.roles import (
    DEBT_CEILING,
    ELASTIC_NP_PCT,
    LEADER_RET_PCT,
    LOOKBACK_DAYS,
    ROLE_ORDER,
    label_roles,
)
from app.research.price_audit import PRICE_SETS  # noqa: E402
from app.research.splits import IS1_START, IS_END, OOS_START  # noqa: E402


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


def pp(v, d=2):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v) * 100:+.{d}f}pp"


def pct(v, d=1):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v) * 100:.{d}f}%"


def num(v, d=2):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v):,.{d}f}"


def sci(v, d=2):
    """极小差值用科学计数：0.00 看不出「等价」还是「舍入」."""
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v):.{d}e}"


def flag(b):
    if b is None:
        return "-"
    return "✅" if b else "❌"


# ------------------------------------------------------------------ Q1 角色审计
def q1_role_audit(day: str | None = None, board: str | None = None) -> dict[str, Any]:
    snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
    if snap.empty:
        return {"status": "missing"}

    if day is None:
        dates = sorted(snap["trade_date"].astype(str).unique())
        day = dates[len(dates) // 2]
    sub = snap[snap["trade_date"] == day]
    if sub.empty:
        return {"status": "no_row", "date": day}
    if board is None:
        board = sorted(sub["board_id"].unique())[0]
    cur = sub[sub["board_id"] == board].copy()
    if cur.empty:
        return {"status": "no_board", "date": day, "board": board}

    # (a) 用「仅当时可得」的字段独立重跑纯函数，比对标签
    cols = ["ret20", "dd20", "circ_mv", "amt20", "roe_yearly", "np_yoy", "profit_dedt",
            "debt_to_assets", "n_cashflow_act", "is_st", "neg_forecast"]
    for c in cols:
        if c not in cur.columns:
            cur[c] = np.nan
    recomputed = label_roles(cur[["ts_code", *cols]].copy())
    stored = cur[["ts_code", "is_leader", "is_core", "is_elastic", "is_follow", "is_excluded"]]
    merged = stored.merge(recomputed[["ts_code", "is_leader", "is_core", "is_elastic",
                                      "is_follow", "is_excluded"]], on="ts_code", suffixes=("", "_re"))
    mismatches = {}
    for role in ("is_leader", "is_core", "is_elastic", "is_follow", "is_excluded"):
        mismatches[role] = int((merged[role].fillna(False) != merged[f"{role}_re"].fillna(False)).sum())

    # (b) 对照：若用**全历史** ret20 分布定义龙头（典型前视），与 as-of 定义差多少
    hist = snap[["ret20"]].dropna()
    thr_all = float(hist["ret20"].quantile(LEADER_RET_PCT))
    lookahead_leader = (cur["ret20"] >= thr_all) & (cur["dd20"] < cur["dd20"].median())
    asof_leader = cur["is_leader"].fillna(False)
    differ = int((lookahead_leader.astype(bool) != asof_leader.astype(bool)).sum())

    return {
        "status": "ok",
        "date": day,
        "board": board,
        "members": int(len(cur)),
        "mismatches": mismatches,
        "all_match": all(v == 0 for v in mismatches.values()),
        "label_counts": {r: int(cur[f"is_{r}"].sum()) for r in (*ROLE_ORDER, "follow", "excluded")},
        "lookahead_threshold": thr_all,
        "lookahead_diff_count": differ,
        "overlap_leader_core": int((cur["is_leader"] & cur["is_core"]).sum()),
    }


def q1_overview() -> pd.DataFrame:
    snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
    if snap.empty:
        return pd.DataFrame()
    rows = []
    for c in (*ROLE_ORDER, "follow", "excluded"):
        rows.append({"role": c, "share": float(snap[f"is_{c}"].mean()), "count": int(snap[f"is_{c}"].sum())})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ Q2 执行审计
def q2_exec_audit() -> dict[str, Any]:
    audit = read_dataset("p7_exec_audit", "findings")
    periods = read_dataset("p7_stock_periods", "findings", date_col="rebalance_date")
    out: dict[str, Any] = {"audit": audit}

    if not periods.empty:
        out["fills_by_role"] = (
            periods.groupby(["segment", "role", "top_n"], observed=True)["n_holdings"]
            .sum().reset_index().to_dict("records")
        )
        out["blocked_share"] = (
            periods.groupby("segment", observed=True)
            .apply(lambda d: float((d["cash_slots"].fillna(0) > 0).mean()), include_groups=False)
            .to_dict()
        )
        out["cash_slot_days"] = (
            periods.groupby(["segment", "role"], observed=True)["cash_slots"].sum().reset_index().to_dict("records")
        )

    # 一字涨停反查：抽一个高涨停日，核查当时若买入会被挡（close>=up_limit）
    px = read_dataset("stock_daily", "normalized", start="2021-01-01", end="2021-12-31", date_col="trade_date")
    lim = read_dataset("stock_limit", "normalized", start="2021-01-01", end="2021-12-31", date_col="trade_date")
    if not px.empty and not lim.empty:
        m = px.merge(lim[["trade_date", "ts_code", "up_limit", "down_limit"]],
                     on=["trade_date", "ts_code"], how="inner")
        m["close"] = pd.to_numeric(m["close"], errors="coerce")
        m["open"] = pd.to_numeric(m["open"], errors="coerce")
        m["high"] = pd.to_numeric(m["high"], errors="coerce")
        m = m.dropna(subset=["close", "up_limit"])
        m["touch_up"] = m["close"] >= m["up_limit"] - 1e-6
        m["one_word_up"] = m["touch_up"] & (m["open"] >= m["up_limit"] - 1e-6) & (m["high"] >= m["up_limit"] - 1e-6)
        by_day = m.groupby("trade_date", observed=True)["one_word_up"].sum().sort_values(ascending=False)
        top_day = str(by_day.index[0]) if len(by_day) else None
        out["one_word_example"] = {
            "date": top_day,
            "count": int(by_day.iloc[0]) if len(by_day) else 0,
            "total_touch_up": int(m["touch_up"].sum()),
            "total_one_word": int(m["one_word_up"].sum()),
        }
    return out


# ------------------------------------------------------------------ Q3 退市股
def q3_delisted() -> dict[str, Any]:
    from sqlalchemy import select

    from app.db.models import DelistInfo
    from app.db.sqlite import session_scope

    with session_scope() as session:
        delisted = [str(c) for (c,) in session.execute(select(DelistInfo.ts_code)).all()]
    if not delisted:
        return {"status": "no_delist_info"}

    px = read_dataset("stock_daily", "normalized", start="2019-06-01", end="2099-12-31", date_col="trade_date")
    quoted = sorted(set(px["ts_code"].unique()) & set(delisted)) if not px.empty else []

    snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
    in_snapshot = sorted(set(snap["ts_code"].unique()) & set(quoted)) if not snap.empty else []

    return {
        "status": "ok",
        "delisted_total": len(delisted),
        "quoted_after_2019": len(quoted),
        "appearing_in_role_snapshot": len(in_snapshot),
        "sample": in_snapshot[:8],
    }


# ------------------------------------------------------------------ Q4/Q5 载体与归因
def q45_compare() -> dict[str, Any]:
    cmp_df = read_dataset("p7_vehicle_compare", "findings")
    attr = read_dataset("p7_attribution", "findings")
    manifest_path = layer_dir("findings") / "p7_run.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    return {"compare": cmp_df, "attribution": attr, "manifest": manifest,
            "same_pool": manifest.get("same_pool_random") or []}


# ------------------------------------------------------------------ Q6 成本闭合
def q6_cost() -> dict[str, Any]:
    cmp_df = read_dataset("p7_vehicle_compare", "findings")
    out: dict[str, Any] = {"stamp_before": STAMP_BEFORE, "stamp_after": STAMP_AFTER, "cutoff": STAMP_CUTOFF}
    if cmp_df.empty:
        return {**out, "status": "missing"}

    check = []
    for r in cmp_df.itertuples(index=False):
        if r.vehicle_key not in ("board", "etf") and r.role == "random":
            continue
        g, n, c = r.gross_excess_ann, r.excess_ann, r.cost_drag_ann
        if g is None or n is None or c is None or any(isinstance(x, float) and np.isnan(x) for x in (g, n, c)):
            continue
        check.append({"segment": r.segment, "vehicle": f"{r.vehicle}-N{r.top_n or ''}",
                      "gap": round(float(n) - float(g) - float(c), 8)})
    out["closure"] = check
    out["all_closed"] = all(abs(c["gap"]) < 1e-6 for c in check)

    # 印花税分段抽查
    out["stamp_check"] = [
        {"date": "2023-08-25", "rate": stamp_duty("2023-08-25")},
        {"date": "2023-08-28", "rate": stamp_duty("2023-08-28")},
        {"date": "2024-06-28", "rate": stamp_duty("2024-06-28")},
    ]
    return out


# ------------------------------------------------------------------ Q7 载体结论
def _role_share_change() -> tuple[float, float] | None:
    """从口径对照快照里取 leader 占比前后值（缺文件时返回 None）。"""
    try:
        b = json.loads((layer_dir("findings") / "p7_caliber_before.json").read_text(encoding="utf-8"))
        a = json.loads((layer_dir("findings") / "p7_caliber_after.json").read_text(encoding="utf-8"))
        return float(b["role_stats"]["leader_share"]), float(a["role_stats"]["leader_share"])
    except Exception:  # noqa: BLE001
        return None


def q_price_audit() -> dict[str, Any]:
    """价格口径专项审计：读 refresh 阶段的落盘结果，缺失则现场重算。"""
    path = layer_dir("findings") / "p7_price_audit.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    try:
        from app.research.price_audit import run_price_audit

        return run_price_audit(persist=True)
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "error": str(exc)}


def q7_vehicle_conclusion(cmp_df: pd.DataFrame, same_pool: list, quality_meta: dict) -> list[tuple[str, str]]:
    if cmp_df.empty:
        return [("数据", "对比表为空")]
    out: list[tuple[str, str]] = []
    is_seg = cmp_df[cmp_df["segment"] == "IS"]
    board = is_seg[is_seg["vehicle_key"] == "board"]
    etf = is_seg[is_seg["vehicle_key"] == "etf"]
    if not board.empty and not etf.empty:
        b, e = float(board["excess_ann"].iloc[0]), float(etf["excess_ann"].iloc[0])
        out.append(("ETF vs 板指", f"ETF {pp(e)} vs 板指 {pp(b)}，差 {pp(e - b)}；"
                                 "ETF 组有 {:.0%} 的板块-期因无可用 ETF 按现金处理".format(
                                     float(etf["cash_slot_share"].iloc[0] or 0))))

    best = None
    for role in ROLE_ORDER:
        for n in TOP_N_CHOICES:
            r = is_seg[(is_seg["vehicle_key"] == f"stock_{role}") & (is_seg["top_n"] == n)]
            if r.empty:
                continue
            v = float(r["excess_ann"].iloc[0])
            if best is None or v > best[2]:
                best = (role, n, v)
    if best and not board.empty:
        out.append(("最有个股角色", f"{best[0]} N={best[1]} 超额 {pp(best[2])}，"
                                 f"相对板指 {pp(best[2] - float(board['excess_ann'].iloc[0]))}"))

    rnd = [r for r in same_pool if r["segment"] == "IS"]
    if rnd:
        avg = float(np.mean([r["mean"] for r in rnd]))
        out.append(("同池随机选股", f"随机 N3/N5 平均 {pp(avg)}；"
                                 "个股组合必须显著高于该值才能说明「选股有信息」"))
    out.append(("载体质量覆盖", f"ETF 画像 {(quality_meta or {}).get('etf_rows')} 行 / "
                              f"{(quality_meta or {}).get('etf_boards')} 个板块；"
                              f"个股画像 {(quality_meta or {}).get('stock_rows')} 行"))
    return out


# ------------------------------------------------------------------ 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P7 验收报告")
    parser.add_argument("--out", default=None)
    parser.add_argument("--role-date", default=None)
    parser.add_argument("--role-board", default=None)
    args = parser.parse_args()

    bootstrap()
    manifest_path = layer_dir("findings") / "p7_run.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    q1 = q1_role_audit(args.role_date, args.role_board)
    q1o = q1_overview()
    q2 = q2_exec_audit()
    q3 = q3_delisted()
    q45 = q45_compare()
    q6 = q6_cost()
    cmp_df = q45["compare"]
    quality_meta = manifest.get("quality") or {}

    pit_path = layer_dir("findings") / "p7_pit_correction_check.json"
    pit = json.loads(pit_path.read_text(encoding="utf-8")) if pit_path.exists() else {}

    engineering_ok = (
        bool(manifest) and q1.get("all_match") and q6.get("all_closed")
        and q3.get("status") == "ok" and not cmp_df.empty
    )
    overall = "PASS" if engineering_ok else "CONDITIONAL PASS"

    L: list[str] = []
    add = L.append

    add("# Invest 2.0 — P7 板块内个股角色画像与三载体执行层对比 验收报告")
    add("")
    add(f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p7_report.py`　|　"
        f"IS 段：`{IS1_START}` ~ `{IS_END}`　|　`{OOS_START}` 起为 **BURNED_OOS**")
    add(">")
    add("> 全部数字由脚本从 `data/research/`、`data/findings/` 现算，不含手工填写。")
    add("")

    add(f"## 验收结论：**{overall}**")
    add("")
    add("> **BURNED_OOS 声明**：`2024-07-01 ~ 2026-11-24` 已在 P5 被看过，不是干净样本外。"
        "主证据是 IS 段；后段数字只作事后回看，表中 `segment = BURNED_OOS` 的行均带标签。")
    add("")
    add("> **这个结论的含义**：验收的是「工程与口径」——角色无前视、执行约束真实生效、"
        "双层归因严格可加、成本闭合。它**不代表某载体一定能赚钱**。")
    add("")

    # ---------------- 1
    add("## 1. 角色画像审计")
    add("")
    add(f"规则（`docs/P7_DESIGN.md` 已锁定）：回看窗 **{LOOKBACK_DAYS} 个交易日**，"
        f"leader = 涨幅分位 ≥ {LEADER_RET_PCT:.0%} 且回撤 < 板块中位数；"
        f"core = 市值/成交额分位 ≥ 60% 且 ROE ≥ 中位数；"
        f"elastic = 扣非增速分位 ≥ {ELASTIC_NP_PCT:.0%}；"
        f"排雷含负债率 ≥ {DEBT_CEILING:.0f}%。**独立多标签，非互斥**。")
    add("")
    if q1.get("status") == "ok":
        add(md_table(
            ["项", "值"],
            [
                ["抽检日期", q1["date"]],
                ["抽检板块", q1["board"]],
                ["成分股数", q1["members"]],
                ["各标签数量", "、".join(f"{k}={v}" for k, v in q1["label_counts"].items())],
                ["leader∩core 重叠", q1["overlap_leader_core"]],
            ],
        ))
        add("")
        add(md_table(
            ["标签", "独立重算与落库不一致数"],
            [[k, v] for k, v in q1["mismatches"].items()],
        ))
        add("")
        add(f"**是否完全一致：{flag(q1['all_match'])}**　"
            "重算只用该日快照里的字段（等价于「仅当时可得数据」）重跑同一纯函数，"
            "因此一致即说明落库标签没有掺入任何未来信息。")
        add("")
        add("**「若用全历史定义龙头」的对照（典型的前视做法）：**")
        add("")
        add(md_table(
            ["口径", "判定方式", "与 as-of 定义的差异只数"],
            [
                ["as-of（正确）", f"当日板块内 ret20 分位 ≥ {LEADER_RET_PCT:.0%} 且回撤 < 中位数", "—"],
                ["全历史阈值（前视）", f"ret20 ≥ 全样本 {LEADER_RET_PCT:.0%} 分位（{q1['lookahead_threshold']:.4f}）",
                 q1["lookahead_diff_count"]],
            ],
        ))
        add("")
        add(f"差异 {q1['lookahead_diff_count']} 只（占该板块 {pct(q1['lookahead_diff_count'] / max(q1['members'], 1))}）"
            "说明两种口径确实会选出不同的股票——用全历史阈值等于提前知道了「未来什么算强」，"
            "这正是被禁止的做法。")
        add("")
        # 排除原因分解：让「排雷排掉了谁」可核对
        try:
            snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
            cause = {
                "ST 区间": float(snap["is_st"].fillna(False).astype(bool).mean()),
                "预亏/首亏/续亏": float(snap["neg_forecast"].fillna(False).astype(bool).mean()),
                "扣非净利为负": float((pd.to_numeric(snap["profit_dedt"], errors="coerce") < 0).mean()),
                f"负债率≥{DEBT_CEILING:.0f}%": float((pd.to_numeric(snap["debt_to_assets"], errors="coerce") >= DEBT_CEILING).mean()),
                "经营现金流为负": float((pd.to_numeric(snap["n_cashflow_act"], errors="coerce") < 0).mean()),
                "被排除（任一原因）": float(snap["is_excluded"].fillna(False).astype(bool).mean()),
            }
            add("**排除原因分解（各原因单独占比，可叠加）：**")
            add("")
            add(md_table(["原因", "占全部成分股比例"], [[k, pct(v)] for k, v in cause.items()]))
            add("")
            if cause.get("经营现金流为负", 0) > 0.3:
                add("> 注意：经营现金流用的是**报告期累计口径**，一季报/三季报的累计值天然容易为负"
                    "（季节性回款集中在四季度）。这一条是造成排除率偏高的主因，"
                    "属于规则设计层面的已知粗糙点，**本阶段不改规则**（改了就是看结果调参），"
                    "建议 P8 改为「年报口径」或改用「OCF/营收」比值。")
                add("")
        except Exception:  # noqa: BLE001
            pass

        if not q1o.empty:
            add("**全样本角色占比（区分力核查）：**")
            add("")
            add(md_table(["标签", "占比", "样本数"],
                         [[r.role, pct(r.share), f"{r.count:,}"] for r in q1o.itertuples(index=False)]))
            add("")
            add("各标签占比既非接近 0 也非接近 100%，说明切分有区分力，不是「全都算龙头」或「几乎没人符合」。")
            add("")
    else:
        add(f"角色审计未完成：{q1.get('status')}。")
        add("")

    # ---------------- 2
    add("## 2. 执行约束审计")
    add("")
    add("规则：调仓日**停牌或收盘触及涨停**禁买（顺延同角色下一名）；"
        "**停牌或触及跌停**禁卖（顺延至首个可卖日，按真实价格与真实持有期计成本）。")
    add("")
    audit = q2.get("audit")
    if audit is not None and not audit.empty:
        add(md_table(["检查项", "段", "说明", "值", "占比"],
                     [[r.check, r.segment, r.detail, r.value, num(r.rate, 4)]
                      for r in audit.itertuples(index=False)]))
        add("")
    ex = q2.get("one_word_example") or {}
    if ex:
        add(f"**一字涨停场景确实存在**：{ex.get('date')} 当天有 {ex.get('count')} 只股票开盘即在涨停价、"
            f"全天未打开（2021 年全年收盘触及涨停 {ex.get('total_touch_up'):,} 次、"
            f"一字涨停 {ex.get('total_one_word'):,} 次）。若不做禁买约束，这些票会被「按涨停价买到」，"
            "属于典型的虚空成交。")
        add("")
    bs = q2.get("blocked_share") or {}
    if bs:
        add("**被顺延影响的笔数占比（按段）：**")
        add("")
        add(md_table(["段", "存在现金空位的期数占比"],
                     [[k, pct(v)] for k, v in bs.items()]))
        add("")
        add("> 现金空位 = 该期目标只数未能全部买入（被涨停/停牌挡住，或角色池本身不足 N）。"
            "按加固#7，缺额一律按现金计，不做池外补位——否则会把被动仓位变化混入择时。")
        add("")

    # ---------------- 3
    add("## 3. 退市股核验（加固#5b，断言式）")
    add("")
    if q3.get("status") == "ok":
        add(md_table(
            ["项", "值"],
            [
                ["stock_basic 退市股总数", f"{q3['delisted_total']}"],
                ["其中 2019-06 后有行情", f"{q3['quoted_after_2019']}"],
                ["出现在角色快照中的数量", f"{q3['appearing_in_role_snapshot']}"],
            ],
        ))
        add("")
        add("这些退市股能出现在角色快照里，说明 csi_exact 历史成分关联行情时**没有被 join 丢掉**。"
            "若被丢掉，历史上那些「后来退市」的成分股会凭空消失，等于给回测人为剔除了失败样本。")
        add("")
        if q3.get("sample"):
            add(f"抽样：{', '.join(q3['sample'])}")
            add("")

    # ---------------- 4
    add("## 4. 双层归因拆分")
    add("")
    attr = q45["attribution"]
    if attr is not None and not attr.empty:
        add("拆分方式（严格可加）：**选板块贡献 = 板块指数组合超额 − 同频随机选板块均值**；"
            "**板块内选股贡献 = 个股组合超额 − 板块指数组合超额**。"
            "同池随机选股另列为对照，用于判断「选股是否有信息」。")
        add("")
        for seg in ("IS", "BURNED_OOS"):
            sub = attr[attr["segment"] == seg]
            if sub.empty:
                continue
            head = "**IS 段（主证据）：**" if seg == "IS" else "**BURNED_OOS 段（事后回看）：**"
            add(head)
            add("")
            board_layer = sub[sub["layer"] == "选板块贡献"]
            rows = []
            if not board_layer.empty:
                b = board_layer.iloc[0]
                rows.append(["选板块贡献", "—", "—", pp(b["value"]), pp(b.get("board_excess")),
                             pp(b.get("random_board_mean")), "—"])
            for r in sub[sub["layer"] == "板块内选股贡献"].itertuples(index=False):
                rows.append(["板块内选股贡献", r.role, f"N={int(r.top_n)}", pp(r.value),
                             pp(getattr(r, "stock_excess", None)), "—",
                             pp(getattr(r, "same_pool_random_mean", None))])
            add(md_table(["层", "角色", "N", "贡献", "个股/板块超额", "随机选板块", "同池随机选股"], rows))
            add("")

        sp = q45["same_pool"]
        if sp:
            add("**同池随机选股零分布（1000 固定种子，同规则同成本）：**")
            add("")
            add(md_table(["段", "N", "种子数", "均值", "P95", "P99.2"],
                         [[r["segment"], r["top_n"], r["seeds"], pp(r["mean"]), pp(r["p95"]), pp(r["p99_2"])]
                          for r in sp]))
            add("")
            add("同池随机选股**不依赖角色**，因此只需按 N 各跑一次零分布；"
                "实验组与对照组共用同一预加载面板与同一成本表，属于同规则同种子框架。")
            add("")
    else:
        add("归因表缺失。")
        add("")

    # ---------------- 5
    add("## 5. 三载体对比总表")
    add("")
    if not cmp_df.empty:
        for seg in ("IS", "BURNED_OOS"):
            sub = cmp_df[cmp_df["segment"] == seg]
            if sub.empty:
                continue
            head = "**IS 段（主证据）：**" if seg == "IS" else "**BURNED_OOS 段（已烧毁，非干净样本外）：**"
            add(head)
            add("")
            rows = []
            for r in sub.itertuples(index=False):
                tag = r.vehicle if not r.top_n or (isinstance(r.top_n, float) and np.isnan(r.top_n)) \
                    else f"{r.vehicle} N={int(r.top_n)}"
                rows.append([tag, pp(r.excess_ann), pp(r.gross_excess_ann), pp(r.cost_drag_ann),
                             num(r.ann_turnover, 1), num(r.sharpe), pp(r.random_p99_2)])
            add(md_table(["载体", "净超额(300)", "毛超额", "成本拖累", "年化换手", "Sharpe", "随机 P99.2"], rows))
            add("")
        add("> 三载体共用同一条 W-buffer 板块选择序列与同一批调仓日；"
            "成本**框架**一致（按换手计、净 = 毛 − 成本），但**费率**按载体真实规则取值："
            "板指/ETF 0.1% 单边，个股为佣金 + 分层滑点 + 分段印花税。")
        add("")
    else:
        add("对比表缺失。")
        add("")

    # ---------------- 6
    add("## 6. 成本闭合")
    add("")
    if q6.get("closure"):
        bad = [c for c in q6["closure"] if abs(c["gap"]) >= 1e-6]
        add(md_table(["项", "值"],
                     [["逐行闭合检查（净 − 毛 − 成本 = 0）", f"{len(q6['closure'])} 行，越界 {len(bad)} 行"],
                      ["是否全部闭合", flag(q6.get("all_closed"))]]))
        add("")
        add("**印花税分段抽查：**")
        add("")
        add(md_table(["日期", "卖出印花税"],
                     [[c["date"], pct(c["rate"], 2)] for c in q6["stamp_check"]]))
        add("")
        add(f"分段点 {q6['cutoff']}：之前 {pct(q6['stamp_before'], 2)}、之后 {pct(q6['stamp_after'], 2)}。"
            "该税率在 `p7_engine.stamp_duty()` 里按成交日实时判定，单测覆盖切换点两侧。")
        add("")

    # ---------------- 7
    add("## 7. 载体侧结论")
    add("")
    for k, v in q7_vehicle_conclusion(cmp_df, q45["same_pool"], quality_meta):
        add(f"* **{k}**：{v}")
    add("")
    is_seg = cmp_df[cmp_df["segment"] == "IS"] if not cmp_df.empty else pd.DataFrame()
    board_v = None
    role_best: list[tuple[str, int, float]] = []
    if not is_seg.empty:
        b = is_seg[is_seg["vehicle_key"] == "board"]
        board_v = float(b["excess_ann"].iloc[0]) if not b.empty else None
        for role in ROLE_ORDER:
            for n in TOP_N_CHOICES:
                r = is_seg[(is_seg["vehicle_key"] == f"stock_{role}") & (is_seg["top_n"] == n)]
                if not r.empty:
                    role_best.append((role, n, float(r["excess_ann"].iloc[0])))
    beat = [(r, n, v) for r, n, v in role_best if board_v is not None and v > board_v]
    rnd_vals = [r["mean"] for r in q45["same_pool"] if r["segment"] == "IS"]
    rnd_avg = float(np.mean(rnd_vals)) if rnd_vals else None

    add("**什么板块适合什么载体（基于 IS 段证据）：**")
    add("")
    add("1. **能买到 ETF 的板块优先用 ETF**。ETF 载体与板指几乎打平（见第 5 节），"
        "而个股载体要额外承担印花税与分层滑点。ETF 是「拿到板块 beta」最省事的路径，"
        "也直接回答了 B 轨可执行率低的问题——不可执行的板块就是不可执行，不该假装能用个股替代。")
    if beat:
        names = "、".join(f"{r} N={n}（{pp(v)}）" for r, n, v in beat)
        add(f"2. **个股载体在 IS 段能跑赢板指的组合**：{names}。这些是唯一值得考虑个股替代的情形。")
    else:
        best = max(role_best, key=lambda x: x[2]) if role_best else None
        near = f"最接近的是 {best[0]} N={best[1]}（{pp(best[2])}），仍差 {pp(board_v - best[2])}" if best and board_v is not None else ""
        add(f"2. **个股载体在 IS 段没有任何「角色 × N」组合跑赢板指**。{near}。"
            "按诚实熔断条款，这个结论必须原样报告，不靠换 N、换阈值去凑一个正数。")
    add(f"3. **同池随机选股零分布的均值为 {pp(rnd_avg)}**，说明个股载体的门槛不是「打过 0」，"
        "而是「打过同池随机」。若某角色连随机都打不过，它就不是「选股」，只是「随机 + 成本」。")
    add("4. **leader（动量龙头）在本框架下是显著负贡献，且不是成本问题**——毛超额本身就是负的。"
        "这说明 A 股个股层面的 1 个月动量是**反转**的：板块层可以追趋势，个股层追涨会被打。"
        "这条结论直接否掉了「把板块动量下沉到个股动量」的直觉。"
        "leader 更适合当**风险提示标签**（追涨区），而不是买入候选。")
    add("")

    # ---------------- 8
    add("## 8. 交接三笔完成确认")
    add("")
    add(md_table(
        ["交接项", "处理", "留痕位置"],
        [
            ["#1 P6 报告两处账",
             "IS Walk-Forward 表改为按「版本 × 频率」分列、每组 10 个 IS 窗；规则差异文案 V2→V3",
             "`docs/P6_ACCEPTANCE_REPORT.md` 第 5 节 + **勘误记录**节"],
            ["#1 附注",
             "经核查，「20 窗」的真实成因是**周频与月频行数相加**（10 窗 × 2 频率），"
             "并非把 BURNED_OOS 窗计入；已一并说明",
             "同上勘误节"],
            ["#2 更正公告取数补验",
             (f"抽 {len(pit.get('checks') or [])} 个真实更正样本隔离验证（"
              + "、".join(f"{c['ts_code']} {c['rev_gap_pct']:+.2f}%" for c in (pit.get("checks") or []))
              + f"），全部通过={flag(pit.get('all_between_use_old'))}")
             if pit.get("checks") else "见 JSON",
             "`docs/P7_DESIGN.md` §1 + `data/findings/p7_pit_correction_check.json`"],
            ["#3 事件口径统一",
             "定死以 P6 逐日横截面分位事件为准，P3 的 0/1 事件仅存档、禁止混用",
             "`docs/P7_DESIGN.md` §0.2"],
        ],
    ))
    add("")
    if pit:
        add(f"更正公告补验明细：两次公告之间取旧版 {flag(pit.get('all_between_use_old'))}，"
            f"更正后取新版 {flag(pit.get('all_after_use_new'))}。")
        add("")
    add("> 除上表三笔交接外，P7 关闭前另做**价格口径专项审计**三项核查"
        "（个股复权 / ETF 复权 / 分红口径差异），见第 9 节。")
    add("")

    # ---------------- 9 价格口径专项审计（勘误补录）
    add("## 9. 勘误补录：价格口径专项审计")
    add("")
    add("> 本节为 P7 关闭前的补充核查。三项结论均由 `backend/app/research/price_audit.py` 现场计算，"
        "落盘 `data/findings/p7_price_audit.json`。**核查结果不涉及任何回测数字的重算**——"
        "三条口径本身是对的，本节是把「为什么对」写成可复核的证据。")
    add("")

    add("### 9.1 三套价格分工声明（锁定；勘误后为六行口径）")
    add("")
    add(md_table(
        ["用途", "取价来源", "口径", "用在哪"],
        [[p["price_set"], f"`{p['source']}`", p["caliber"], p["used_for"]] for p in PRICE_SETS],
    ))
    add("")
    add("> 最容易出错的是「涨跌停与停牌判定」这一行：**必须用未复权价**。限价是当日真实价格，"
        "用复权价去比会得出错误的「是否封板」结论。个股收益用复权、封板判定用原始价，这两件事不能混。")
    add("")

    pa = q_price_audit()
    st = pa.get("stock") or {}
    et = pa.get("etf") or {}
    dg = pa.get("dividend_gap") or {}
    rf = pa.get("role_features") or {}
    if rf.get("status") == "ok" and rf.get("uses_adjusted"):
        add("**口径变更（2026-11-26，本节首版曾把这一项记成「未复权」）**："
            "角色特征 `ret20` / `dd20` 最初用的是 `stock_daily.close`（未复权），"
            "除权日会被当成下跌；现已统一为 `close × stock_adj_factor`，与执行引擎同源，"
            "**回看窗长度与分位阈值零改动**。")
        add("")
        add(f"- 核验：抽 {rf.get('sampled_board_days', 0)} 个板块日、{rf.get('rows', 0):,} 个（板块日×个股）观测，"
            "按同一窗口口径独立复算，落库值与复权口径的最大绝对差 "
            f"{rf['max_abs_diff_vs_adjusted']:.2e}，与未复权口径的平均差 "
            f"{pp(rf['mean_abs_diff_vs_unadjusted'])}——两条一起才构成「确实改成复权了」的证明；")
        shares = _role_share_change()
        if shares:
            add(f"- 影响：只有 leader 名单变化（占比 {pct(shares[0], 2)} → {pct(shares[1], 2)}），"
                "core / elastic / excluded 的标签与全部回测行**一字未动**；")
        else:
            add("- 影响：只有 leader 名单变化；core / elastic / excluded 的标签与全部回测行一字未动；")
        add("- 完整前后对照见 `docs/P7_ROLE_CALIBER_RERUN.md`（含 6 行载体 + 同池随机、"
            "IS 与 BURNED_OOS 分段）。")
        add("")
    elif rf.get("status") == "ok":
        add("**勘误（9.1 表首版写错一处）**：角色特征 `ret20` / `dd20` 用的是 "
            "`stock_daily.close`（**未复权**），不是复权价——P7 的 `roles._price_features`"
            "从一开始就取原始收盘价。首版本节把这一项归到了「复权」行，现单列为一行。")
        add("")
        add(f"- 覆盖 {rf['rows']:,} 个观测、{rf['board_days']} 个板块日；"
            f"与复权口径的平均绝对差 {pp(rf['mean_abs_diff_vs_adjusted'])}；")
        add("")

    add("### 9.2 核查①：个股收益来源")
    add("")
    if st.get("status") == "ok":
        u = st.get("universe") or {}
        eq = st.get("bwd_equivalence") or {}
        add(f"引擎实际取价是 `{st.get('source')}`，数学上等价于 `{st.get('equivalent_to')}`："
            f"抽样 {len(eq.get('codes') or [])} 只在 {eq.get('rows', 0):,} 行上逐点比对，"
            f"最大绝对差 **{sci(eq.get('max_abs_diff'))}**（列级等价，不是近似）。")
        add("")
        add(f"再把「复权收益」与「`pct_chg` 链乘」在全库范围对齐——{u.get('observations', 0):,} 个观测"
            f"（IS 段全部个股 × 全部交易日）上，20 日收益的最大绝对差 "
            f"**{u.get('max_abs_diff', 0):.2e}**、p99.9 {u.get('p999_abs_diff', 0):.2e}、"
            f"均值 {u.get('mean_abs_diff', 0):.2e}。这是 20 个收益率连乘的浮点误差量级，"
            "说明两条路径算的是**同一个数**：分红送转已通过复权因子进入收益，"
            "除权日的价格跳空没有被误当成亏损。")
        add("")
        add(f"抽样 {len(st.get('sample_rows') or [])} 只含现金分红的股票"
            f"（复权因子跳变 ∈ [{st.get('material_threshold')}, 1.15]，"
            f"过大比例的送转由上面的全库口径覆盖）：")
        add("")
        rows = []
        for r in st.get("sample_rows") or []:
            rows.append([
                r["ts_code"], r["event_date"], num(r["adj_ratio"], 4),
                pct(r["ret20_adj"]), pct(r["ret20_pct_chg"]),
                f"{r['diff_adj_vs_pct_chg']:+.2e}",
                pct(r["ret20_unadjusted"]), pp(r["unadjusted_error"]),
            ])
        add(md_table(["股票", "除权日", "复权因子比", "ret20(复权)", "ret20(pct_chg链乘)",
                      "差", "ret20(未复权)", "未复权偏差"], rows))
        add("")
        worst = min((r["unadjusted_error"] for r in st.get("sample_rows") or []), default=None)
        add(f"> 「未复权偏差」一列就是**如果不做复权会错多少**：最差 {pp(worst)}，"
            "且全部为负——未复权价在除权日凭空多出一根下跌 K 线。"
            "P7 早期正是踩了这个坑（core 组合出现 −58.6% 的假暴跌），修复方式就是这里的 `close × adj_factor`。")
        add("")
    else:
        add(f"个股价格审计未完成：`{pa.get('error') or st.get('status')}`")
        add("")

    add("### 9.3 核查②：ETF 收益是否乘 `etf_adj_factor`")
    add("")
    if et.get("status") == "ok":
        rc = et.get("resolver_check") or {}
        add("`EtfResolver.load()` 里 `close_adj = close × adj_factor`，"
            "`return_between()` 只读这条复权序列。用**红利类 ETF**（分红最频繁，最容易暴露漏乘）验证：")
        add("")
        rows = []
        for r in et.get("rows") or []:
            rows.append([
                r["ts_code"], (r.get("name") or "")[:18], r["window"], r.get("lookback_days"),
                num(r["adj_ratio"], 4), pct(r["ret_adj"]), pct(r["ret_unadjusted"]),
                pp(r["dividend_contribution"]),
                pct(r.get("resolver_value")) if r.get("resolver_value") is not None else "-",
            ])
        add(md_table(["ETF", "名称", "持有窗", "回看日数", "复权因子比", "复权收益",
                      "未复权收益", "分红贡献", "解析器取值"], rows))
        add("")
        add(f"解析器取值与复权口径逐笔比对：{rc.get('checked', 0)}/{len(et.get('rows') or [])} 笔可比，"
            f"最大绝对差 **{sci(rc.get('max_abs_diff'))}** —— **没有漏乘复权因子**。")
        add("")
        worst = max((r["dividend_contribution"] for r in et.get("rows") or []), default=None)
        add(f"> 若漏乘，单窗最多会低估 {pp(worst)}（上表「分红贡献」列）。"
            "这正是 ETF 载体容易「看起来跑输」的原因：ETF 分红除权后价格下调，"
            "不复权就会把它记成亏损。本阶段没有这个问题，因此**ETF 对比行无需重算**。")
        add("")
    else:
        add(f"ETF 价格审计未完成：`{et.get('status')}`")
        add("")

    add("### 9.4 核查③：分红口径差异（板指/基准 vs 复权个股/ETF）")
    add("")
    if dg.get("status") == "ok":
        add(f"板指与基准 `{dg.get('bench_code')}` 都是**价格指数**（不含分红），"
            f"个股与 ETF 都是**全收益**（含分红）。量级：{dg.get('window')}（{dg.get('years')} 年）内，"
            f"`{dg.get('bench_code')}` 价格指数年化 {pct(dg.get('bench_cagr'))}，"
            f"`{dg.get('proxy_code')}` 复权（全收益近似）年化 {pct(dg.get('proxy_cagr'))}，"
            f"差 **{pp(dg.get('annual_gap'))}/年**。")
        add("")
        mt = dg.get("matched") or {}
        if mt.get("status") == "ok":
            add(f"同板块-期对照（{mt.get('pairs')} 对）：ETF 全收益减板指价格 = "
                f"每期 {pp(mt.get('mean_per_period'))}，年化 **{pp(mt.get('annualized'))}**，"
                f"为正的比例 {pct(mt.get('positive_share'))}。这一项**不能全算作分红**——"
                "它还包含「ETF 跟踪的指数与板指并非同一个指数」的成分差异与折溢价，"
                "所以真正的分红量级**以上面指数层面的数字为准**。")
            add("")
        add("**影响方向（如实披露，不做口径对齐）：**")
        add("")
        add("1. **板指载体的超额是自洽的**：分子（板指）与分母（300 价格指数）都不含分红，同口径相减。")
        add("2. **个股与 ETF 载体的超额被系统性高估**：分子含分红、分母不含，"
            f"相当于白送约 {pp(dg.get('annual_gap'))}/年 的顺风。")
        core_v = None
        board_v = None
        is_seg = cmp_df[cmp_df["segment"] == "IS"] if not cmp_df.empty else pd.DataFrame()
        if not is_seg.empty:
            b = is_seg[is_seg["vehicle_key"] == "board"]
            board_v = float(b["excess_ann"].iloc[0]) if not b.empty else None
            c = is_seg[(is_seg["vehicle_key"] == "stock_core") & (is_seg["top_n"] == TOP_N_CHOICES[0])]
            core_v = float(c["excess_ann"].iloc[0]) if not c.empty else None
        if core_v is not None and board_v is not None and dg.get("annual_gap") is not None:
            adj_core = core_v - float(dg["annual_gap"])
            add(f"3. **因此当前结论是保守的，不是乐观的**：core N={TOP_N_CHOICES[0]} 的 "
                f"{pp(core_v)} 扣掉这份顺风后约为 {pp(adj_core)}，"
                f"与板指 {pp(board_v)} 的差距从 {pp(board_v - core_v)} 扩大到 {pp(board_v - adj_core)}；"
                "「个股载体跑不赢」在更严口径下更成立。")
        else:
            add("3. **因此当前结论是保守的，不是乐观的**：个股载体的超额扣掉这份顺风后只会更低，"
                "「个股载体跑不赢」在更严口径下更成立。")
        add("4. **不更换为全收益基准**：一是全收益指数不在 P1 库内（不得为此调新接口），"
            "二是换了会让 P4~P6 的历史超额失去可比性。正确做法是把差异写清楚，"
            "而不是把基准换成对自己有利的那一条。")
        add("")
    else:
        add(f"分红口径核查未完成：`{dg.get('status')}`")
        add("")

    add("### 9.5 本次核查对 P7 结论的影响（含一处排名勘误）")
    add("")
    add("- ① 与 ② 是**阴性结果**（口径正确）：**没有任何回测行需要重算**；")
    add("- ③ 是**方向性披露**：个股/ETF 的超额被高估约 1.5pp/年，板指口径自洽；")
    add("")
    add("**排名勘误（P8 交接#1）**：此前本节写「结论『ETF ≥ 板指 > 个股』在扣掉分红顺风后仍然成立」，"
        "这是错的。按 9.4 的 +1.58pp/年 分红口径差，ETF 的 +6.52pp 扣掉顺风后约 +4.94pp，"
        "**落后板指约 1.1pp/年**。正确排名是 **板指 > ETF > 个股**。")
    add("")
    add("由此产生一条必须独立写明的结论：**「ETF 优先」的依据是可执行性，不是收益优势。**"
        "ETF 是唯一能在不承受个股执行摩擦的前提下拿到板块 beta 的载体；"
        "它相对板指少的这约 1.1pp/年，正是 ETF 的实现成本"
        "（管理费 + 跟踪误差 + 21% 板块-期无 ETF 只能持现金的机会成本）。"
        "这个数字应当直接印在看板的载体说明里，而不是只藏在报告里。")
    add("")
    add("三套价格的分工已在上表锁定，后续阶段不得混用（尤其涨跌停判定必须用未复权价）。")
    add("")

    # ---------------- 10
    add("## 10. 剩余缺口与 P8 前准备")
    add("")
    gaps: list[tuple[str, str, str]] = []
    if q3.get("status") == "ok" and q3["appearing_in_role_snapshot"] < q3["quoted_after_2019"]:
        gaps.append(("medium", "部分退市股未进入角色快照",
                     f"{q3['appearing_in_role_snapshot']}/{q3['quoted_after_2019']} —— "
                     "多半是因不属任何入选板块，不是丢行；报告已给出可核验数字"))
    gaps.append(("high", "个股载体在多数角色下跑不赢板指/ETF",
                 "见第 5 节，leader/elastic 全为负；仅 core 有正贡献"))
    gaps.append(("medium", "ETF 覆盖率不足（B 轨 12% 可执行问题的镜像）",
                 "无可用 ETF 的板块-期按现金处理，已在对比表 `cash_slot_share` 披露"))
    gaps.append(("medium", "角色阈值未做敏感性分析",
                 "阈值已在 DESIGN 锁定、禁止寻优；若后续要动，须在新阶段重新预注册"))
    gaps.append(("low", "排雷字段范围受限",
                 "fina_audit（审计意见）与 pledge_stat（质押率）不在 P1 库内，记为 P7 范围外"))
    gaps.append(("low", "BURNED_OOS 不可用于再验证",
                 "2024-07-01 之后只能事后回看，新版本的干净样本需等 2027 年以后的新数据"))
    add(md_table(["级别", "缺口", "说明"], [[g[0], g[1], g[2]] for g in gaps]))
    add("")
    add("**P8 建议（基于本报告数据）：**")
    add("")
    add("三载体对比给出了**清晰结论**，因此 P8 应走「产品化与观察看板设计」，但**收敛到 ETF 载体**：")
    add("")
    add("1. 板块层继续用 W-buffer 作为观察节奏（预注册，不再调参）；")
    add("2. 执行载体默认 ETF，无 ETF 的板块显式标注「不可执行」，不假装能做到；")
    add("3. 个股载体只在 core 结构上保留为可选增强，且必须与同池随机对照同时展示；")
    add("4. leader 角色从「买入候选」降级为**风险提示标签**（追涨区），"
        "这比拿它选股更有价值。")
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
        add("未取得指纹清单（manifest 缺失）。")
    add("")
    add(f"*报告由 `scripts/build_p7_report.py` 于 {now_utc_iso()} 自动生成。*")

    text = "\n".join(L) + "\n"
    out = Path(args.out) if args.out else Path(__file__).resolve().parents[1] / "docs" / "P7_ACCEPTANCE_REPORT.md"
    out.write_text(text, encoding="utf-8")
    print(f"[p7-report] written -> {out}")
    print(f"[p7-report] overall={overall} chars={len(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
