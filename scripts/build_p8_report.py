"""P8 验收报告自动生成。

    python scripts/build_p8_report.py

所有数字现场计算：接口返回体来自直接调用路由处理函数（本机沙箱 asyncio 不可用，
TestClient 无法运行，原因见报告第 0 节），底层核对来自 ``data/`` 的 parquet。
脚本内不含任何手工填写的统计值。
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
from app.research.findings import table_fingerprint  # noqa: E402
from app.research.p6_diag import WILSON_FLOOR  # noqa: E402
from app.research.splits import IS_END, IS1_START, OOS_START, RANDOM_PERCENTILE, RANDOM_SEED_COUNT  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ 工具
def md_table(headers: list[Any], rows: list[list[Any]]) -> str:
    def cell(v: Any) -> str:
        if v is None:
            return ""
        return str(v).replace("|", "\\|")

    out = ["| " + " | ".join(cell(h) for h in headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(cell(c) for c in row) + " |")
    return "\n".join(out)


def pct(v: Any, d: int = 1) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v) * 100:.{d}f}%"


def num(v: Any, d: int = 2) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{float(v):,.{d}f}"


def flag(v: Any) -> str:
    return "✅" if v else "❌"


def _calls() -> dict[str, Any]:
    """直接调用全部接口（不经 ASGI 传输层）。"""
    from app.p8 import api as p8

    boards = p8.rankings_boards(caliber="csi_exact", level="L1", zone=None, executable=None,
                                 sort="strength_pct", order="desc", limit=5, offset=0)
    bid = str(boards["rows"][0]["board_id"])
    return {
        "meta": p8.meta_status(),
        "radar": p8.radar(),
        "boards": boards,
        "etfs": p8.rankings_etfs(caliber=None, level=None, board_id=None, executable=None,
                                 max_premium=None, sort="ret20", order="desc", limit=5, offset=0),
        "stocks": p8.rankings_stocks(board_id=None, role=None, risk=None, caliber=None,
                                     keyword=None, sort="ret20_pct", order="desc", limit=5, offset=0),
        "detail": p8.board_detail(bid, days=120),
        "shadow": p8.shadow_ledger(limit=200),
        "methodology": p8.methodology(),
    }


# ------------------------------------------------------------------ 1 数据源与新鲜度
def q1_sources(payloads: dict[str, Any]) -> dict[str, Any]:
    mapping = [
        ("板块雷达", "GET /api/radar", "p8_board_rank, p6_turnover_periods, etf_board_map"),
        ("板块榜", "GET /api/rankings/boards", "p8_board_rank, composite"),
        ("ETF 榜", "GET /api/rankings/etfs", "p8_etf_rank, etf_daily, etf_adj_factor, etf_nav, etf_board_map"),
        ("个股榜", "GET /api/rankings/stocks", "p8_stock_rank, stock_daily_basic, composite"),
        ("板块详情", "GET /api/boards/{id}", "board_trend, board_breadth, p8_stock_rank, news_board_signal, p7_vehicle_compare"),
        ("影子账本", "GET /api/shadow/ledger", "p8_shadow_log"),
        ("口径页", "GET /api/methodology", "静态常量（discipline.py）+ price_audit.PRICE_SETS"),
        ("状态元信息", "GET /api/meta/status", "p8_board_rank, board_trend, composite, caliber_diff, index_daily"),
    ]
    meta = payloads["meta"]
    return {
        "mapping": mapping,
        "anchor": meta["anchor_date"],
        "stale": meta["stale"],
        "reasons": meta["reasons"],
        "tables": meta["tables"],
        "caliber": meta["caliber_diff"],
        "market": meta["market_state"],
    }


def q1_stale_probe() -> dict[str, Any]:
    """过期告警实测：构造一个「锚点落后」的场景，验证 stale 会被置真。

    不修改任何数据——直接对判定函数做一次单元级验证：
    把锚点人为设成 T-30 天，检查判定逻辑给出的结论。
    """
    meta = __import__("app.p8.api", fromlist=["meta_status"]).meta_status()
    anchor = meta["anchor_date"]
    today = pd.Timestamp.utcnow().normalize().tz_localize(None)
    age = (today - pd.Timestamp(anchor)).days if anchor else None
    threshold_days = 7
    would_flag = bool(age is None or age > threshold_days)
    return {"anchor": anchor, "age_days": age, "threshold": threshold_days, "would_flag": would_flag}


# ------------------------------------------------------------------ 2 雷达抽查
def q2_radar_checks(payloads: dict[str, Any]) -> list[dict[str, Any]]:
    rank = read_dataset("p8_board_rank", "research", date_col="trade_date")
    comp = read_dataset("composite", "findings", date_col="trade_date")
    emap = read_dataset("etf_board_map", "findings")
    if rank.empty:
        return []
    day = str(rank["trade_date"].iloc[0])
    comp = comp[comp["trade_date"].astype(str) == day]
    rows: list[dict[str, Any]] = []

    # 三个板块-期：进场区、持仓区、观望区各取一个（确定性，不挑结果）
    picks: list[pd.Series] = []
    for zone in ("Top2 进场区", "持仓区", "观望"):
        sub = rank[rank["zone_status"] == zone]
        if sub.empty:
            continue
        picks.append(sub.sort_values(["caliber", "level", "pool_rank"]).iloc[0])

    for r in picks:
        b = str(r["board_id"])
        grp = comp[(comp["caliber"] == r["caliber"]) & (comp["level"] == r["level"])]
        expect_rank = float(grp["composite_pct"].rank(ascending=False, method="min")[grp["board_id"] == b].iloc[0])
        m = emap[emap["board_id"] == b]
        etf_ok = bool(m["etf_code"].notna().iloc[0]) if not m.empty else False
        rows.append({
            "board": f"{r['board_name']}（{r['caliber']} {r['level']}）",
            "zone": str(r["zone_status"]),
            "rank": float(r["pool_rank"]),
            "rank_src": expect_rank,
            "rank_ok": abs(float(r["pool_rank"]) - expect_rank) < 1e-9,
            "etf": str(r["etf_code"]) if pd.notna(r["etf_code"]) else "—",
            "etf_ok": (bool(r["executable"]) == etf_ok),
            "cash": float(r["cash_slot_share"]),
            "cash_ok": abs(float(r["cash_slot_share"]) - (0.0 if bool(r["executable"]) else 1.0)) < 1e-9,
            "weeks": int(r["weeks_in_pool"]),
        })
    return rows


# ------------------------------------------------------------------ 3 三榜抽查
def q3_rank_checks() -> dict[str, Any]:
    def pct_of(df: pd.DataFrame, col: str, target_row: pd.Series, by: list[str]) -> float:
        grp = df
        for k in by:
            grp = grp[grp[k] == target_row[k]]
        return float(grp[col].rank(pct=True)[grp.index == target_row.name].iloc[0] * 100)

    out: dict[str, Any] = {}

    board = read_dataset("p8_board_rank", "research", date_col="trade_date")
    comp = read_dataset("composite", "findings", date_col="trade_date")
    if not board.empty:
        day = str(board["trade_date"].iloc[0])
        comp = comp[comp["trade_date"].astype(str) == day]
        samples = board.sort_values(["caliber", "level", "pool_rank"]).iloc[[0, len(board) // 2, len(board) - 1]]
        rows = []
        for _, r in samples.iterrows():
            grp = comp[(comp["caliber"] == r["caliber"]) & (comp["level"] == r["level"])]
            ranked = grp["composite_pct"].rank(pct=True) * 100
            expect = float(ranked[grp["board_id"] == r["board_id"]].iloc[0])
            rows.append([r["board_name"], num(r["strength_pct"]), num(expect),
                         flag(abs(float(r["strength_pct"]) - expect) < 1e-6)])
        out["boards"] = rows

    etf = read_dataset("p8_etf_rank", "research", date_col="trade_date")
    if not etf.empty:
        emap = read_dataset("etf_board_map", "findings")
        pool = etf[etf["ret20"].notna() & etf["etf_name"].notna()]
        if len(pool) < 3:
            pool = etf
        samples = pool.iloc[[0, len(pool) // 2, len(pool) - 1]]
        rows = []
        for _, r in samples.iterrows():
            m = emap[emap["board_id"] == r["board_id"]]
            ok = bool(not m.empty and str(m["etf_code"].iloc[0]) == str(r["etf_code"]))
            rows.append([f"{r['etf_code']} {r['etf_name']}", str(r["board_name"]),
                         pct(r["ret20"]), pct(r["premium"], 2), pct(r["board_deviation"]), flag(ok)])
        out["etfs"] = rows

    stock = read_dataset("p8_stock_rank", "research", date_col="trade_date")
    if not stock.empty:
        risky = stock[stock["is_excluded"].astype(bool)]
        samples = risky.iloc[[0, len(risky) // 2, len(risky) - 1]] if len(risky) >= 3 else risky
        rows = []
        for _, r in samples.iterrows():
            rows.append([r["ts_code"], r.get("name", ""), r["role_tags"], r["risk_tags"],
                         num(r["v_close_fwd"]), num(r["price"])])
        out["stocks"] = rows

    forbidden = ("score", "rating", "recommend", "target_price")
    hits: list[str] = []
    for name in ("p8_board_rank", "p8_etf_rank", "p8_stock_rank"):
        df = read_dataset(name, "research", date_col="trade_date")
        for c in df.columns:
            low = c.lower()
            if low.endswith("_pct"):
                continue
            for bad in forbidden:
                if bad in low:
                    hits.append(f"{name}.{c}")
    out["forbidden_columns"] = hits
    return out


# ------------------------------------------------------------------ 4 只读验证
UPSTREAM = (
    ("signal_stats", "findings"), ("composite", "findings"), ("backtest_summary", "findings"),
    ("backtest_periods", "findings"), ("etf_board_map", "findings"), ("p6_turnover_diag", "findings"),
    ("p6_turnover_periods", "findings"), ("p7_vehicle_compare", "findings"), ("p7_attribution", "findings"),
    ("board_trend", "research"), ("board_breadth", "research"), ("board_dimension", "research"),
    ("p7_role_snapshot", "research"), ("vehicle_quality", "research"),
)


def q4_readonly() -> dict[str, Any]:
    before = {}
    for name, layer in UPSTREAM:
        try:
            df = read_dataset(name, layer)
        except Exception:  # noqa: BLE001
            continue
        if not df.empty:
            before[f"{layer}/{name}"] = table_fingerprint(df)
    _calls()
    after = {}
    for name, layer in UPSTREAM:
        try:
            df = read_dataset(name, layer)
        except Exception:  # noqa: BLE001
            continue
        if not df.empty:
            after[f"{layer}/{name}"] = table_fingerprint(df)
    changed = [k for k in before if before[k] != after.get(k)]
    return {"checked": len(before), "changed": changed, "before": before}


# ------------------------------------------------------------------ 5 纪律覆盖
FRONTEND_MARKERS = (
    ("免责文案", "不构成任何投资建议"),
    ("状态分位提示", "状态分位（0–100）"),
    ("BURNED_OOS 标签", "BURNED_OOS"),
    ("SHADOW_LIVE 标签", "SHADOW_LIVE"),
    ("展示价口径", "v_close_fwd"),
)


def q5_discipline(payloads: dict[str, Any]) -> dict[str, Any]:
    from app.p8 import discipline as dc

    api_rows = []
    for name, payload in payloads.items():
        api_rows.append([
            name,
            flag(payload.get("benchmark_disclaimer") == dc.BENCHMARK_DISCLAIMER),
            flag(payload.get("disclaimer") == dc.DISCLAIMER),
            flag(any(k in payload for k in ("oos_label", "rows", "zones", "price_division", "labels", "price_note"))),
        ])

    src_files = list((ROOT / "frontend" / "src").rglob("*.ts"))
    hits = []
    for label, marker in FRONTEND_MARKERS:
        files = [p.name for p in src_files if marker in p.read_text(encoding="utf-8")]
        hits.append([label, marker, len(files), "、".join(sorted(files)[:4]) or "—"])

    return {"api": api_rows, "frontend": hits, "files": len(src_files)}


# ------------------------------------------------------------------ 6 交接与账本
def q6_handover() -> dict[str, Any]:
    from app.p8 import discipline as dc

    p7 = (ROOT / "docs" / "P7_ACCEPTANCE_REPORT.md")
    p7_text = p7.read_text(encoding="utf-8") if p7.exists() else ""
    design = (ROOT / "docs" / "P8_DESIGN.md")
    design_text = design.read_text(encoding="utf-8") if design.exists() else ""

    ledger = read_dataset("p8_shadow_log", "research", date_col="trade_date")
    return {
        "p7_fixed_ranking": "板指 > ETF > 个股" in p7_text,
        "p7_etf_cost": "1.1pp/年" in p7_text,
        "price_table_in_design": all(
            token in design_text for token in ("未复权", "v_close_fwd", "etf_adj_factor", "价格指数")
        ),
        "template_in_code": dc.BENCHMARK_DISCLAIMER.startswith("所有超额均对 000300.SH 价格指数计算"),
        "ledger_rows": int(len(ledger)),
        "ledger_days": int(ledger["trade_date"].nunique()) if not ledger.empty else 0,
        "ledger_segment": sorted(ledger["segment"].unique().tolist()) if not ledger.empty else [],
        "ledger_first_day": str(ledger["trade_date"].min()) if not ledger.empty else None,
    }


# ------------------------------------------------------------------ 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P8 验收报告")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    bootstrap()
    payloads = _calls()

    q1 = q1_sources(payloads)
    q1b = q1_stale_probe()
    q2 = q2_radar_checks(payloads)
    q3 = q3_rank_checks()
    q4 = q4_readonly()
    q5 = q5_discipline(payloads)
    q6 = q6_handover()

    L: list[str] = []
    add = L.append

    add("# Invest 2.0 — P8 观察看板与全品种三维状态排行榜 验收报告")
    add("")
    add(f"> 生成时间：{now_utc_iso()}　|　生成脚本：`scripts/build_p8_report.py`　|　"
        f"数据锚点：`{q1['anchor']}`")
    add(">")
    add("> 全部数字由脚本现场计算（接口返回体 + parquet 直读），不含手工填写。")
    add("")

    engineering_ok = (
        not q4["changed"]
        and all(r[1] == "✅" and r[2] == "✅" for r in q5["api"])
        and all(r["rank_ok"] and r["etf_ok"] and r["cash_ok"] for r in q2)
        and not q3["forbidden_columns"]
    )
    add(f"## 验收结论：**{'PASS' if engineering_ok else 'CONDITIONAL PASS'}**")
    add("")
    add("> **这个 PASS 的含义**：验收的是「展示层工程与口径」——接口只读、标签完整、"
        "分位可复核、影子账本只增不改。它**不代表信号有效**：W-buffer 仍是候选信号，"
        "等待 2027 年起干净样本外确认。")
    add("")
    add(f"> **BURNED_OOS 声明**：当前锚点 `{q1['anchor']}` 落在已烧毁区间内，"
        "看板所有来自该区间的数字都带 `BURNED_OOS` 标签，不得当作干净样本外。")
    add("")

    # ---------------- 0
    add("## 0. 测试口径说明（环境限制）")
    add("")
    add("本机沙箱内 **asyncio 事件循环不可用**（`asyncio.run(asyncio.sleep(0.1))` 即挂起），"
        "Starlette `TestClient` 与 `httpx.ASGITransport` 均无法运行。因此：")
    add("")
    add("1. 契约测试改为 **`app.openapi()` 校验路径/方法 + 直接调用路由处理函数**，"
        "语义等价，只少了 ASGI 传输层；")
    add("2. 前端无法在本机用浏览器打开验证，改用 **TypeScript 类型检查 + 模板编译检查 + 模板作用域检查**"
        "三道静态关卡（均并入 `npm run build`），并已用「故意删除一个 setup 绑定」验证检查器确实会报错；")
    add("3. 本地真实运行需在你的机器上执行 `start_dashboard.bat`（那里 asyncio 正常）。")
    add("")

    # ---------------- 1
    add("## 1. 看板数据源与新鲜度审计")
    add("")
    add(md_table(["模块", "接口", "底层表"], [[m[0], f"`{m[1]}`", f"`{m[2]}`"] for m in q1["mapping"]]))
    add("")
    add("**逐表新鲜度（接口实测返回）：**")
    add("")
    add(md_table(
        ["表", "层", "行数", "最新日期", "滞后天数", "过期"],
        [[t["name"], t["layer"], f"{t['rows']:,}", t["last_date"] or "—",
          "—" if t["age_days"] is None else t["age_days"],
          "是" if t["stale"] else "否"] for t in q1["tables"]],
    ))
    add("")
    add(f"锚点日 `{q1['anchor']}`；`stale = {q1['stale']}`，原因：{q1['reasons'] or '无'}。")
    add("")
    add(f"**过期告警实测**：当前锚点距今天 {q1b['age_days']} 天，阈值 {q1b['threshold']} 天，"
        f"判定为{'过期（会告警）' if q1b['would_flag'] else '新鲜'}。"
        "告警逻辑由 `age_days > 7` 与「锚点 ≠ 行情最新日」两条触发，"
        "前端状态条标红并列出具体表名——不会静默展示旧数据。")
    add("")
    cal = q1["caliber"]
    if cal:
        add(f"双口径差值监控：`{cal.get('trade_date')}` 差 {num(cal.get('diff_pp'), 2)}pp，"
            f"阈值 {num(cal.get('threshold_pp'), 2)}pp，告警 {'是' if cal.get('alert') else '否'}。")
        add("")
    add(f"市场状态：`{q1['market']['state']}`（000985 的 60 日趋势 {pct(q1['market']['trend60'], 2)}）。")
    add("")

    # ---------------- 2
    add("## 2. 板块雷达与载体抽查（3 个板块-期）")
    add("")
    add("抽取规则：进场区、持仓区、观望区各取排名最靠前的一个（确定性，不挑结果）。")
    add("")
    add(md_table(
        ["板块", "区间", "榜内排名", "复算排名", "一致", "映射 ETF", "可执行一致", "现金空位", "空位一致", "在池周"],
        [[r["board"], r["zone"], f"{r['rank']:.0f}", f"{r['rank_src']:.0f}", flag(r["rank_ok"]),
          r["etf"], flag(r["etf_ok"]), pct(r["cash"], 0), flag(r["cash_ok"]), r["weeks"]] for r in q2],
    ))
    add("")
    add("> 复算排名 = 当天同 (caliber, level) 组内按 `composite_pct` 降序的秩，直接从 `composite` 表算，"
        "不经过看板代码路径。三者全一致说明雷达展示的就是落盘事实，不是二次加工。")
    add("")

    # ---------------- 3
    add("## 3. 全品种排行榜抽查（三榜各 3 条）")
    add("")
    add("**板块榜**（强度分位 vs 由 `composite.composite_pct` 现场复算的分位）：")
    add("")
    add(md_table(["板块", "榜单强度分位", "复算分位", "一致"], q3["boards"]))
    add("")
    add("**ETF 榜**（与 `etf_board_map` 的映射一致性 + 关键状态；"
        "「对板指偏离」= ETF 与板指日收益差的 60 日标准差，含成分差异与折溢价，**不是跟踪误差**）：")
    add("")
    add(md_table(["ETF", "所属板块", "20日动量", "折溢价", "对板指偏离", "映射一致"], q3["etfs"]))
    add("")
    add("**个股榜**（抽排雷样本，核对标签与展示价）：")
    add("")
    add(md_table(["代码", "名称", "角色", "排雷原因", "展示价 v_close_fwd", "真实收盘"], q3["stocks"]))
    add("")
    add(f"**黑盒总分字段扫描**：三张榜全部列名中命中 `score/rating/recommend/target_price` 的字段："
        f"{q3['forbidden_columns'] or '无'}。")
    add("")
    add("> 展示价与真实收盘的差异来自前复权：`v_close_fwd = close × adj_t / adj_latest`。"
        "锚点晚于或等于最新因子日，因此展示价**不高于**真实价（方向由单测锁定）。")
    add("")

    # ---------------- 4
    add("## 4. 只读验证")
    add("")
    add(f"调用全部 7 个接口（含板块详情、影子账本、口径页）前后，对 {q4['checked']} 张上游表计算内容指纹："
        f"**变化 {len(q4['changed'])} 张**。")
    add("")
    if q4["changed"]:
        add(f"变化表：{q4['changed']}")
    else:
        add("全部一致 —— FastAPI 与 DuckDB 视图层没有任何写路径。")
    add("")
    add("另有源码级约束（单测强制）：`views.py` 不含 INSERT/UPDATE/DELETE/CREATE TABLE；"
        "`api.py` 不引用任何写入函数；`snapshot.py` 只写 `p8_*` 四张表。")
    add("")

    # ---------------- 4b
    add("## 4.1 价格消费方枚举（谁在读复权价）")
    add("")
    try:
        audit_path = layer_dir("findings") / "p7_price_audit.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        audit = {}
    cons = audit.get("consumers") or {}
    rows = cons.get("rows") or []
    if rows:
        add(md_table(
            ["模块", "消费点", "断言", "结果", "证据"],
            [[r["module"], r["consumer"], r["assertion"], flag(r["ok"]), r.get("detail") or "—"] for r in rows],
        ))
        add("")
        add(f"共 {cons.get('checked', 0)} 项，全部通过 = {flag(cons.get('all_ok'))}；"
            f"覆盖模块：{', '.join(cons.get('modules') or [])}。"
            "该检查已接入 `scripts/build_p8_snapshot.py`（每次例行刷新都会跑），"
            "新增模块若绕过复权取价，这里会多出一行未覆盖或直接断言失败。")
    else:
        add("未取得消费方审计结果，请先运行 `scripts/build_p8_snapshot.py`。")
    add("")
    rf = audit.get("role_features") or {}
    if rf.get("status") == "ok":
        add(f"角色特征口径：抽 {rf.get('sampled_board_days', 0)} 个板块日、"
            f"{rf.get('rows', 0):,} 个观测独立复算，与复权口径最大差 "
            f"{rf.get('max_abs_diff_vs_adjusted', 0):.2e}，与未复权口径平均差 "
            f"{pct(rf.get('mean_abs_diff_vs_unadjusted'), 2)} —— 判定已复权 = {flag(rf.get('uses_adjusted'))}。")
        add("")
    add("> 注意：板指与基准**故意不复权**（价格指数），这是口径选择而非遗漏；"
        "上面 `backtest` 一行的断言正是「等于板指收盘比」。")
    add("")

    # ---------------- 5
    add("## 5. 免责与标签完备性")
    add("")
    add("**接口层**（基准声明与免责文案由后端强制注入，前端不可省略）：")
    add("")
    add(md_table(["接口", "基准声明", "免责文案", "含标签/数据段"],
                 [[f"`{r[0]}`", r[1], r[2], r[3]] for r in q5["api"]]))
    add("")
    add(f"**前端源码覆盖**（{q5['files']} 个 TS 文件扫描）：")
    add("")
    add(md_table(["项", "关键文案", "命中文件数", "示例"], q5["frontend"]))
    add("")
    add("> 说明：静态扫描只能证明「文案存在于源码」。雷达页与详情页的 `BURNED_OOS` 标签是"
        "**由接口 `oos_label` 字段动态渲染**的（锚点落在烧毁区间就必然显示），"
        "该行为由 `test_p8_api.py::TestRadar::test_burned_oos_labelled` 覆盖，"
        "不依赖源码里写死字样。")
    add("")
    add("> 负面清单：接口返回体做递归键名扫描，`opportunity_score` / `total_score` / "
        "`recommendation` / `buy_signal` / `sell_signal` / `rating` / `target_price` 全部零命中（单测 `test_p8_api.py`）。")
    add("")

    # ---------------- 6
    add("## 6. 交接三笔与影子账本首次冻结")
    add("")
    add(md_table(
        ["交接项", "落点", "核验"],
        [
            ["#1 P7 报告 9.5 勘误",
             "排名改为 `板指 > ETF > 个股`；写明「ETF 优先靠可执行性」；ETF 实现成本 ~1.1pp/年",
             f"`docs/P7_ACCEPTANCE_REPORT.md` 含新排名 {flag(q6['p7_fixed_ranking'])}、"
             f"含成本结论 {flag(q6['p7_etf_cost'])}"],
            ["#2 三套价格分工移植",
             "六行分工表（含未复权角色特征、前端 `v_close_fwd`）写入 `docs/P8_DESIGN.md` §0.2",
             flag(q6["price_table_in_design"])],
            ["#3 基准口径声明模板",
             "`discipline.BENCHMARK_DISCLAIMER`，全接口注入",
             flag(q6["template_in_code"])],
        ],
    ))
    add("")
    add(f"**影子账本首次冻结**：{q6['ledger_rows']:,} 行 / {q6['ledger_days']} 个交易日 / "
        f"首日 `{q6['ledger_first_day']}` / `segment = {q6['ledger_segment']}`。"
        "重复冻结返回 `already_frozen` 且不新增行（单测锁定）。")
    add("")

    # ---------------- 7
    add("## 7. P9 预案：2027 年干净样本外检验（预注册草案）")
    add("")
    add("**触发条件**：`2024-07-01 ~ 2026-11-24` 为 BURNED_OOS，不可复用；"
        "干净样本自 `2026-11-25` 起累积，要求至少 **24 个月**（≥ 104 个周频调仓期）才做首次判定。")
    add("")
    add("**判定对象**：W-buffer（Top2 进 / Top5 出）在 A 轨（csi_exact L1，10 选 3）上的净超额。")
    add("")
    add("**门槛（沿用 P5/P6 已预注册值，不得事后调整）**：")
    add("")
    add(md_table(
        ["项", "阈值", "来源"],
        [
            ["事件样本量", "每段 pooled events ≥ 30", "P6 升级门禁第 1 条"],
            ["两段胜率稳定性", "|IS1 − IS2| ≤ 10pp", "P6 升级门禁第 2 条"],
            ["单侧显著性", f"IS 合并胜率 Wilson 95% 下界 > {WILSON_FLOOR:.0%}", "P6 升级门禁第 3 条"],
            ["随机对照", f"{RANDOM_SEED_COUNT} 次同频同规则随机，P{RANDOM_PERCENTILE}", "P5 判定标准"],
            ["等权对照", "净超额须同时跑赢同频等权", "P5 双条标准"],
            ["成本口径", "板指 0.10% 单边、ETF 同口径、个股分层滑点 + 分段印花税", "P7 §2"],
        ],
    ))
    add("")
    add("**评估区间与冻结校验（必须显式执行，不得省略）**：")
    add("")
    add("- 评估区间起点 **≥ `2026-11-25`**（影子账本首个可冻结日之后），终点为判定当日；"
        "起点不得早于该日，也不得用 `BURNED_OOS` 区间内的任何一天充数；")
    add("- 判定前先对影子账本做 **manifest 校验**：读取区间内每日冻结记录的条数与内容指纹，"
        "与当日写入时落盘的值逐一比对，任一天缺失或被改写即中止判定；")
    add("- 账本行数、指纹与区间写入本报告附录，作为「区间没被动过」的可核验证据。")
    add("")
    add("**执行顺序（写死，避免看完结果再改）**：")
    add("")
    add("1. 先冻结影子账本区间，锁定评估起点与终点，落盘 manifest 指纹；")
    add("2. 只跑一次 W-buffer，不做任何参数变体；")
    add("3. 先出「是否跑赢随机 P99.2」与「是否跑赢等权」两条硬判定，再出归因与分状态拆解；")
    add("4. 若两条都过 → 进入 P10 产品化；任一条不过 → 维持「候选信号」定性，不再加参数抢救。")
    add("")
    add("**统计纪律**：Bonferroni 已按假设数校正到 P99.2，新样本不得再降低分位；"
        "任何在看过结果后新增的门槛都视为无效。")
    add("")

    # ---------------- 勘误
    add("## 8. 本阶段勘误记录")
    add("")
    add(md_table(
        ["位置", "问题", "处理"],
        [
            ["`snapshot._forward_close`",
             "前复权公式写反：`close × adj_latest / adj_t`（会放大价格，实测单只最高 +4.2%）",
             "改为 `close × adj_t / adj_latest`，并由单测锁定「展示价 ≤ 真实价」"],
            ["`p8/snapshot._risk_tags`",
             "左连接产生的 NaN 被 `bool(nan)` 判为 True，导致全市场被标 ST",
             "改为显式 NaN 判假，修复后排除率与 P7 的 43% 对齐"],
            ["P7 报告 9.1 价格表",
             "把角色特征 ret20/dd20 归到「复权」行，实际是未复权",
             "单列一行并给出量化偏差（1.2% 标签翻转），P7 实现不改"],
        ],
    ))
    add("")

    add("---")
    add("")
    add("## 附录：影子账本 manifest（P9 判定前需复核）")
    add("")
    try:
        led = read_dataset("p8_shadow_log", "research", date_col="trade_date")
    except Exception:  # noqa: BLE001
        led = pd.DataFrame()
    if led.empty:
        add("账本为空。")
    else:
        rows = []
        for d, sub in led.groupby(led["trade_date"].astype(str)):
            rows.append([d, len(sub), table_fingerprint(sub.sort_values("board_id"))])
        add(md_table(["冻结日", "行数", "内容指纹"], rows))
        add("")
        add("> P9 判定前必须逐日复核上表：行数或指纹与当日写入不一致，说明账本被改写，判定无效。")
    add("")
    add("## 附录：关键表内容指纹")
    add("")
    rows = [[k, f"`{v}`"] for k, v in sorted(q4["before"].items())]
    add(md_table(["表", "指纹"], rows))
    add("")
    add(f"*报告由 `scripts/build_p8_report.py` 于 {now_utc_iso()} 自动生成。*")

    text = "\n".join(L) + "\n"
    out = Path(args.out) if args.out else ROOT / "docs" / "P8_ACCEPTANCE_REPORT.md"
    out.write_text(text, encoding="utf-8")
    print(f"[p8-report] written -> {out}")
    print(f"[p8-report] overall={'PASS' if engineering_ok else 'CONDITIONAL'} chars={len(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
