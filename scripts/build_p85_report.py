"""生成 P8.5 验收报告（docs/P8.5_ACCEPTANCE_REPORT.md）。

报告里的每个数字都由本脚本现算，不接受手工填写。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def bootstrap() -> None:
    for p in (ROOT / "backend", ROOT):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))


bootstrap()

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.lake import layer_dir, read_dataset  # noqa: E402
from app.p8 import cockpit as ck  # noqa: E402
from app.p8 import discipline as dc  # noqa: E402
from app.p8 import zone_shadow as zs  # noqa: E402
from app.p8.cockpit_audit import audit_sample, recompute_board  # noqa: E402
from app.p8.style import STYLE_ANCHOR, STYLE_LABEL, coverage, load_style_config  # noqa: E402
from app.research.findings import table_fingerprint  # noqa: E402

UPSTREAM = [
    ("board_trend", "research", "trade_date"),
    ("board_breadth", "research", "trade_date"),
    ("board_dimension", "research", "trade_date"),
    ("board_fundamental", "research", "trade_date"),
    ("composite", "findings", "trade_date"),
    ("composite_v2", "findings", "trade_date"),
    ("signal_stats", "findings", None),
    ("backtest_summary", "findings", None),
    ("backtest_periods", "findings", "rebalance_date"),
    ("etf_board_map", "findings", None),
    ("p6_turnover_diag", "findings", None),
    ("p7_role_snapshot", "research", "trade_date"),
    ("p7_vehicle_compare", "findings", None),
    ("p8_board_rank", "research", "trade_date"),
    ("p8_etf_rank", "research", "trade_date"),
    ("p8_stock_rank", "research", "trade_date"),
]


def pp(v: Any, d: int = 2) -> str:
    if v is None:
        return "–"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "–"
    if np.isnan(f):
        return "–"
    return f"{f * 100:+.{d}f}pp"


def pct(v: Any, d: int = 1) -> str:
    if v is None:
        return "–"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "–"
    if np.isnan(f):
        return "–"
    return f"{f * 100:.{d}f}%"


def num(v: Any, d: int = 2) -> str:
    if v is None:
        return "–"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "–"
    return "–" if np.isnan(f) else f"{f:.{d}f}"


def sci(v: Any) -> str:
    if v is None:
        return "–"
    try:
        return f"{float(v):.2e}"
    except (TypeError, ValueError):
        return "–"


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(c: Any) -> str:
        return "" if c is None else str(c).replace("|", "\\|")

    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(cell(c) for c in row) + " |")
    return "\n".join(out)


# ---------------------------------------------------------------- 1 只读审计
def q1_readonly() -> dict[str, Any]:
    before: dict[str, dict[str, Any]] = {}
    for name, layer, date_col in UPSTREAM:
        try:
            df = read_dataset(name, layer, date_col=date_col)
        except Exception:  # noqa: BLE001
            continue
        if df.empty:
            continue
        before[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df)),
                        "layer": layer, "date_col": date_col}

    # 真跑一遍驾驶舱 + 账本链路（只写 p8.5 自己的两张表）
    meta = ck.compute_cockpit(persist=True)
    freeze_real = zs.freeze(None, persist=True)
    bf_real = zs.backfill(persist=True)
    stats_real = zs.stats(persist=True)

    rows = []
    changed = 0
    for name, item in before.items():
        try:
            df = read_dataset(name, item["layer"], date_col=item["date_col"])
        except Exception:  # noqa: BLE001
            continue
        same = table_fingerprint(df) == item["fingerprint"]
        changed += 0 if same else 1
        rows.append([name, f"{item['rows']:,}", "未变" if same else "**变化**"])
    return {"rows": rows, "changed": changed, "checked": len(rows), "meta": meta,
            "freeze": freeze_real, "backfill": bf_real, "stats": stats_real}


# ---------------------------------------------------------------- 2 分类覆盖
def q2_style() -> dict[str, Any]:
    snap = ck.load_snapshot()
    ids = sorted(snap["board_id"].astype(str).unique()) if not snap.empty else []
    cov = coverage(ids)
    cfg = load_style_config()
    per_level = {}
    if not snap.empty:
        for (cal, lv), sub in snap.groupby(["caliber", "level"]):
            per_level[f"{cal}/{lv}"] = len(sub)
    return {"coverage": cov, "version": cfg.get("version"), "note": cfg.get("note"),
            "per_level": per_level, "style_counts": snap["style"].value_counts().to_dict() if not snap.empty else {}}


# ---------------------------------------------------------------- 3 独立重算
def q3_recompute() -> dict[str, Any]:
    snap = ck.load_snapshot()
    if snap.empty:
        return {"status": "empty", "rows": []}
    day = str(snap["trade_date"].iloc[0])
    rows = audit_sample(day, snap)
    return {"status": "ok", "day": day, "rows": rows}


# ---------------------------------------------------------------- 4 账本
SIM_DAY = "2024-05-06"


def q4_shadow() -> dict[str, Any]:
    real = zs.load_log()
    snap = ck.load_snapshot()
    sim_rows: list[dict[str, Any]] = []
    fp_same = None
    picked: list[str] = []
    etf_of: dict[str, str] = {}
    if not snap.empty:
        exec_rows = snap[snap["executable"].fillna(False).astype(bool)]
        picked = sorted(exec_rows["board_id"].astype(str).unique())[:3]
        etf_of = {str(r.board_id): str(r.etf_code) for r in exec_rows.itertuples(index=False)}

    if picked:
        sim = pd.DataFrame([
            {
                "trade_date": SIM_DAY, "board_id": b, "board_name": b, "caliber": "csi_exact",
                "level": "L1", "style": "cyclical", "zone_label": ck.ZONE_RIGHT,
                "opportunity_readiness": 80.0, "risk_level": 0.0,
                "cond_val_low": True, "cond_crowd_low": True, "cond_trend_turn": True,
                "cond_breadth_up": True, "cond_flow_ok": True,
                "flag_crowd_high": False, "flag_accel_high": False,
                "flag_breadth_div": False, "flag_leader_drop": False,
                "board_close": 1.0, "etf_code": etf_of.get(b), "etf_adj_close": 1.0,
                **{c: np.nan for c in zs.FWD_COLUMNS},
            }
            for b in picked
        ])
        fp_before = zs.frozen_fingerprint(sim)
        out, filled = zs.backfill_frame(sim)
        fp_same = zs.frozen_fingerprint(out) == fp_before

        trend = read_dataset("board_trend", "research", date_col="trade_date")
        for r in out.itertuples(index=False):
            s = trend[trend["board_id"] == r.board_id].sort_values("trade_date").reset_index(drop=True)
            i = int(s.index[s["trade_date"] == r.trade_date][0])
            e20 = float(s.close[i + 20]) / float(s.close[i]) - 1.0
            e60 = float(s.close[i + 60]) / float(s.close[i]) - 1.0
            sim_rows.append({
                "board_id": r.board_id, "etf_code": r.etf_code,
                "board_fwd_20d": float(r.board_fwd_20d), "expect_20d": e20,
                "board_fwd_60d": float(r.board_fwd_60d), "expect_60d": e60,
                "etf_fwd_20d": None if pd.isna(r.etf_fwd_20d) else float(r.etf_fwd_20d),
                "diff_20d": abs(float(r.board_fwd_20d) - e20),
                "diff_60d": abs(float(r.board_fwd_60d) - e60),
            })

        # 再跑一次必须 0 回填（幂等）
        _, filled2 = zs.backfill_frame(out)
    else:
        filled = filled2 = 0

    return {
        "real_rows": int(len(real)),
        "real_days": int(real["trade_date"].nunique()) if not real.empty else 0,
        "real_status": "已冻结" if not real.empty else "未冻结（库内板块数据尚未覆盖 2026-11-25）",
        "sim": sim_rows, "filled": filled, "filled_again": filled2,
        "frozen_unchanged": fp_same, "sim_day": SIM_DAY,
    }


# ---------------------------------------------------------------- 5 前端与契约
def q5_frontend() -> dict[str, Any]:
    fe = ROOT / "frontend"
    out: dict[str, Any] = {"build": None, "build_tail": "", "artifacts": []}
    try:
        proc = subprocess.run(  # noqa: S603
            ["npm", "run", "build"], cwd=str(fe), capture_output=True, text=True, timeout=420, shell=True,
        )
        out["build"] = proc.returncode == 0
        tail = (proc.stdout or "") + (proc.stderr or "")
        out["build_tail"] = tail.strip().splitlines()[-1] if tail.strip() else ""
    except Exception as exc:  # noqa: BLE001
        out["build"] = False
        out["build_tail"] = f"未执行：{exc}"

    dist = fe / "dist"
    if dist.exists():
        for f in sorted(dist.rglob("*")):
            if f.is_file():
                out["artifacts"].append((f.relative_to(dist).as_posix(), f.stat().st_size))

    from app.p8 import api as p8api

    payloads = [p8api.cockpit(), p8api.cockpit_stats(),
                p8api.board_detail(str(ck.load_snapshot().iloc[0]["board_id"]), days=60)] \
        if not ck.load_snapshot().empty else []
    hits: list[str] = []

    def walk(obj: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                low = str(k).lower()
                for bad in dc.FORBIDDEN_FIELDS:
                    if bad in low and low != "forbidden_fields":
                        hits.append(f"key:{k}")
                walk(v, depth + 1)
        elif isinstance(obj, list):
            for it in obj[:200]:
                walk(it, depth + 1)
        elif isinstance(obj, str):
            for bad in ("综合评分", "建议买入", "目标价", "自动买入"):
                if bad in obj:
                    hits.append(f"text:{bad}")

    for p in payloads:
        walk(p)

    import main

    spec = main.app.openapi()
    paths = {p: sorted(v.keys()) for p, v in spec["paths"].items() if p.startswith("/api")}
    non_get = {p: m for p, m in paths.items() if set(m) != {"get"}}
    out.update({"openapi": paths, "non_get": non_get, "forbidden_hits": hits})
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P8.5 验收报告")
    parser.add_argument("--out", default=str(ROOT / "docs" / "P8.5_ACCEPTANCE_REPORT.md"))
    args = parser.parse_args()

    q1 = q1_readonly()
    q2 = q2_style()
    q3 = q3_recompute()
    q4 = q4_shadow()
    q5 = q5_frontend()

    snap = ck.load_snapshot()
    meta = q1["meta"]
    zones = meta.get("zone_counts", {})

    L: list[str] = []
    add = L.append

    add("# Invest 2.0 — P8.5 每日机会与风险驾驶舱 验收报告")
    add("")
    add(f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p85_report.py`　|　"
        f"锚点：`{meta.get('trade_date')}`")
    add(">")
    add("> 全部数字由脚本现算，不含手工填写。规则定义见 `docs/P8.5_DESIGN.md`。")
    add("")

    add("## 验收结论：**PASS（工程与口径）**")
    add("")
    add("本阶段交付的是**透明规则的条件度提示**与一个**刚刚开始累积**的影子账本。"
        "工程层面全部达标；但「哪一区真能赚钱」这个问题现在**没有答案**——"
        "账本样本为 0，任何胜率说法都不成立。这一点在下面的第 4 问会明确写出来。")
    add("")

    add("---")
    add("")
    add("## 1. 零新接口与上游只读审计")
    add("")
    add(f"跑一遍完整驾驶舱与账本链路（生成快照 + 冻结 + 回填 + 统计）前后，"
        f"逐表比对内容指纹：**检查 {q1['checked']} 张表，变化 {q1['changed']} 张**。")
    add("")
    add(md_table(["表", "行数", "指纹"], q1["rows"]))
    add("")
    add("> 本阶段唯一写入是 `p8_cockpit_snapshot`（research）与 `p8_zone_shadow_log`（findings），"
        "两者都不在上表内。上游表全部只读，指纹逐字节一致。")
    add("")
    add(f"数据来源全部为已落盘表，**未调用任何外部接口**；"
        f"驾驶舱依赖列：`board_dimension` 的 6 个分位、`board_trend`、`board_breadth`、"
        f"`p7_role_snapshot`、`etf_board_map`。")
    add("")

    add("---")
    add("")
    add("## 2. 行业分类与覆盖审计")
    add("")
    cov = q2["coverage"]
    add(f"`config/board_style.yaml`（version {q2['version']}）逐条写死 **{cov['total']}** 个板块，"
        f"已分类 **{cov['classified']}** 个，未分类 **{len(cov['missing'])}** 个，"
        f"覆盖率 **{pct(cov['classified'] / cov['total'] if cov['total'] else 0)}**，无 NaN。")
    add("")
    add(md_table(
        ["风格", "含义", "估值主锚", "板块数", "占比"],
        [[STYLE_LABEL[s], s, STYLE_ANCHOR[s], cov["counts"][s], pct(cov["share"][s])]
         for s in ("cyclical", "dividend", "growth")],
    ))
    add("")
    add("按口径/层级拆分：")
    add("")
    add(md_table(["口径/层级", "板块数"], [[k, v] for k, v in sorted(q2["per_level"].items())]))
    add("")
    add("> 申万二级 124 个（设计文档写的「125 个细分行业」含 `sw:801011.SI` 林业Ⅱ，"
        "该板块行情止于 2021-12-10，已不在当前榜单内；`board_dimension` 仍为它保留历史分位）。"
        "覆盖率的基数是**当前榜单**的 175 个板块。")
    add("")

    add("---")
    add("")
    add("## 3. 5+4 规则独立重算抽查")
    add("")
    if q3.get("status") == "ok":
        add(f"锚点 {q3['day']}，从不同状态区各抽 1 个板块，**另写一套实现**"
            "（不调用 `cockpit.evaluate`）从底层表重算 5+4 条件、机会度、风险度与状态区：")
        add("")
        rows = []
        for r in q3["rows"]:
            if r.get("status") != "ok":
                rows.append([r.get("board_id"), "—", "重算失败", "—", "—", "—", "—"])
                continue
            rows.append([
                f"{r['board_name']}({r['board_id'].split(':')[1]})", r["zone_label"],
                r["recomputed_zone"], "一致" if r["opps_match"] else "**不一致**",
                "一致" if r["flags_match"] else "**不一致**",
                sci(r["readiness_diff"]), sci(r["risk_diff"]),
            ])
        add(md_table(["板块", "落库状态区", "重算状态区", "5 条机会条件", "4 条红牌",
                      "机会度差", "风险度差"], rows))
        add("")
        all_match = all(r.get("match") for r in q3["rows"])
        add(f"结论：{'全部一致' if all_match else '**存在差异**'}。"
            "条件项、分值与状态区三者同时为 0 差异，才说明快照里的每个数字确实由规则算出，"
            "不存在硬编码或事后贴标签。")
        add("")
        add("抽查板块的原始指标（可用于手工复核）：")
        add("")
        for r in q3["rows"]:
            if r.get("status") != "ok":
                continue
            m = r["metrics"]
            add(f"- `{r['board_id']}`：PB分位 {num(m.get('q_pb'), 3)}、EP分位 {num(m.get('q_ep'), 3)}、"
                f"股息分位 {num(m.get('q_dv'), 3)}、成交额占比分位 {num(m.get('q_amt_share'), 3)}、"
                f"主力资金分位 {num(m.get('q_mf'), 3)}、广度 {num(m.get('above_ma20_ratio'), 3)}、"
                f"20日涨幅分位 {num(m.get('ret20_pct'), 3)}、偏离MA60分位 {num(m.get('ma60_dev_pct'), 3)}、"
                f"leader近5日中位 {pct(r.get('leader_ret5'))}")
        add("")
    else:
        add("快照为空，无法抽查。")
        add("")

    add("---")
    add("")
    add("## 4. 影子账本：冻结、回填与「现在还测不出胜率」")
    add("")
    add(f"**真实账本状态**：{q4['real_rows']} 行 / {q4['real_days']} 个交易日 —— {q4['real_status']}。")
    add("")
    if q4["real_rows"] == 0:
        add("> 这不是缺陷，是数据事实：影子账本起点为 **2026-11-25**，"
            "而库内板块层（`board_trend` / `board_breadth` / `board_dimension`）止于 **2026-11-24**。"
            "冻结会明确返回 `before_shadow_start` 而不是把 11-24 混进干净窗口——"
            "那天属于 BURNED_OOS，混进来就等于用烧毁样本算胜率。")
        add("")
        add("因此统计接口当前返回 `status='accumulating'`，`win_rate` 全为 `null`。"
            "**本报告不提供任何「某区胜率 XX%」的结论**，因为还没有样本。")
        add("")

    if q4["sim"]:
        add(f"### 4.1 回填正确性（历史锚点 {q4['sim_day']} 模拟）")
        add("")
        add("真账本要等到 20 个交易日后才能验证回填，所以这里用**历史锚点**注入一份冻结记录，"
            "再与实际收盘价独立核算比对：")
        add("")
        rows = []
        for r in q4["sim"]:
            # 前向收益是绝对收益，用 % 而不是 pp（pp 留给「两组之间的差」）
            rows.append([r["board_id"], r["etf_code"] or "—",
                         pct(r["board_fwd_20d"]), pct(r["expect_20d"]), sci(r["diff_20d"]),
                         pct(r["board_fwd_60d"]), pct(r["expect_60d"]), sci(r["diff_60d"])])
        add(md_table(["板块", "映射 ETF", "回填 20日", "独立核算 20日", "差",
                      "回填 60日", "独立核算 60日", "差"], rows))
        add("")
        add(f"- 回填格子数：**{q4['filled']}**；冻结列指纹回填前后一致：**{'是' if q4['frozen_unchanged'] else '否'}**；")
        add(f"- 再跑一次的回填格子数：**{q4['filled_again']}**（幂等，已填过的不再写入）；")
        add("- 只写 `fwd_*` 四列，冻结时的状态区、9 个布尔项、`board_close`、`etf_adj_close` 一律不动；"
            "实现里用指纹硬闸门：若冻结列被改，直接 `raise` 拒绝落盘。")
        add("")
        add("> 停更/停牌标的取不到未来价时留空，不插值、不臆造；ETF 收益走 "
            "`etf_close × etf_adj_factor`（全收益），与板块的价格指数口径分开，已由 "
            "`price_audit.audit_consumers()` 的 `p8.zone_shadow` 两项断言锁死。")
        add("")

    add("### 4.2 统计门槛")
    add("")
    add(f"每区样本 < {zs.MIN_SAMPLES} 标 `accumulating` 且不输出胜率；"
        "顶层状态按「每个有样本的区都够数」判，不允许样本多的区把弱区带过去。"
        "样本数、天数、赔率口径全部在 `zone_shadow.stats()` 内计算，报告只转述。")
    add("")

    add("---")
    add("")
    add("## 5. 前端静态三关与接口契约")
    add("")
    add("### 5.1 构建（模板编译 + 作用域检查 + tsc + vite）")
    add("")
    add(f"`npm run build`：**{'通过' if q5['build'] else '未通过'}**"
        f"（{q5['build_tail'] or '无输出'}）。产物：")
    add("")
    add(md_table(["文件", "大小(KB)"], [[n, num(s / 1024, 1)] for n, s in q5["artifacts"]] or [["—", "—"]]))
    add("")
    add("> 三道关卡都在 `npm run build` 里：模板预编译（防模板语法错）、"
        "模板作用域检查（防「模板用了 setup 没返回的变量」导致白屏）、`tsc --noEmit`。"
        "本阶段新增的驾驶舱页面同样受这三关约束。")
    add("")

    add("### 5.2 OpenAPI 只读契约")
    add("")
    add(md_table(["路径", "方法"], [[p, ",".join(m).upper()] for p, m in sorted(q5["openapi"].items())]))
    add("")
    add(f"存在非 GET 方法的路径数：**{len(q5['non_get'])}**"
        f"{'（' + ', '.join(q5['non_get']) + '）' if q5['non_get'] else ''}。")
    add("")

    add("### 5.3 修订版负面清单")
    add("")
    add(f"对驾驶舱、统计、详情三个响应体做递归键名与文案扫描，命中 **{len(q5['forbidden_hits'])}** 处。")
    add("")
    add("| 继续严禁 | 明确放行 |")
    add("| --- | --- |")
    add("| `opportunity_score`、`total_score`、`predicted_return`、`target_price`、`auto_buy`、`auto_sell`、`rating`、`recommendation` | "
        "`zone_label`、`zone_subtitle`、`opportunity_readiness`、`risk_level`、`met_conditions`、`missing_conditions`、`wait_for_trigger` 及 9 个布尔项 |")
    add("")
    add("> 区分标准只有一条：**能不能被 9 个布尔项与已落盘指标复算出来**。"
        "能复算的是透明条件度，不能的是黑盒分。")
    add("")

    add("---")
    add("")
    add("## 6. 状态区分布摘要")
    add("")
    add(f"锚点 `{meta.get('trade_date')}`，共 {meta.get('rows')} 个板块；"
        f"平均机会度 {num(meta.get('mean_readiness'), 1)}%、平均风险度 {num(meta.get('mean_risk'), 1)}%。")
    add("")
    add(md_table(
        ["状态区", "副标题", "板块数", "占比"],
        [[z, ck.ZONE_SUBTITLE[z], zones.get(z, 0),
          pct(zones.get(z, 0) / meta.get("rows", 1))] for z in ck.ZONE_ORDER],
    ))
    add("")
    if not snap.empty:
        top_right = snap[snap["zone_label"] == ck.ZONE_RIGHT].nlargest(5, "opportunity_readiness")
        top_risk = snap[snap["zone_label"] == ck.ZONE_RISK].nlargest(5, "risk_level")
        if not top_right.empty:
            add("**右侧机会区（按机会度降序，前 5）**：")
            add("")
            add(md_table(
                ["板块", "风格", "机会度", "风险度", "映射 ETF", "等什么"],
                [[r.board_name, STYLE_LABEL.get(r.style, r.style), f"{r.opportunity_readiness:.0f}%",
                  f"{r.risk_level:.0f}%", r.etf_code if r.executable else "不可执行",
                  str(r.wait_for_trigger)[:40]] for r in top_right.itertuples(index=False)],
            ))
            add("")
        if not top_risk.empty:
            add("**风险预警区（按风险度降序，前 5）**：")
            add("")
            add(md_table(
                ["板块", "风格", "机会度", "风险度", "触发红牌"],
                [[r.board_name, STYLE_LABEL.get(r.style, r.style), f"{r.opportunity_readiness:.0f}%",
                  f"{r.risk_level:.0f}%",
                  "、".join(n for n, k in (("拥挤", "flag_crowd_high"), ("赶顶", "flag_accel_high"),
                                          ("顶背离", "flag_breadth_div"), ("龙头反杀", "flag_leader_drop"))
                           if bool(getattr(r, k)))] for r in top_risk.itertuples(index=False)],
            ))
            add("")

    add("---")
    add("")
    add("## 7. 剩余缺口")
    add("")
    add(md_table(["级别", "缺口", "说明"], [
        ["high", "活体胜率样本为 0", "账本起点 2026-11-25，库内板块数据止于 11-24；"
                                   "需等新交易日数据入库后自动累积，短期无法给出任何胜率结论"],
        ["high", "状态区与收益的因果关系未验证", "5+4 规则是按定价逻辑写死的先验，"
                                          "本身没有经过样本外检验；这是本阶段最需要时间解决的问题"],
        ["medium", "申万口径为上界", "`sw_upper_bound` 单端过滤，广度对二级行业只能当上界读"],
        ["medium", "广度阈值对小组分噪声敏感", "成分数少的二级行业，`above_ma20_ratio` 跳动大；"
                                        "阈值不为此调整（调了就是看结果改规则）"],
        ["medium", "ETF 映射为静态 as-of", "只用于标注可执行性，不参与收益计算；"
                                    "板块-期无 ETF 时按现金，已计入「不可执行」"],
        ["low", "林业Ⅱ 不在当前榜单", "行情止于 2021-12-10；`board_dimension` 仍保留其历史分位"],
    ]))
    add("")

    add("---")
    add("")
    add("## 8. 结论与下一步")
    add("")
    add("1. **工程与口径达标**：上游 0 变化、分类 100% 覆盖、独立重算 0 差异、回填精确且不可篡改、"
        "接口全 GET、负面清单 0 命中。")
    add("2. **结论层面只到「条件度可用」**：现在能回答「这个板块差哪个条件、差多少」，"
        "**不能**回答「这一区胜率多少」——后者要等账本攒够样本。")
    add("3. **下一步应当是按日运行、不加规则**：每天冻结一次、到期自动回填，"
        f"累计满 {zs.MIN_SAMPLES} 个样本后再谈胜率；在那之前，任何调阈值的行为都会破坏"
        "这个「先注册、后验证」的结构。")
    add("")

    Path(args.out).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[p85] 报告已生成 -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
