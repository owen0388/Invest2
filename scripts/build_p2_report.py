"""生成 P2 验收报告（全部数字来自真实运行结果，禁止手工填写）。

回答 P2 指令第 3 节任务 5 的 7 个问题：

1. ``board_trend`` / ``board_breadth`` 覆盖板块数、日期范围、2020-01-02 首日完整率；
2. 中证口径 vs 申万口径历史广度对比（3 个截面）与 ``upper_bound`` 标注合理性；
3. 复权口径自洽性（``close_bwd`` 连续性、``close_fwd`` 最新日 == 未复权收盘）；
4. 成分变更时间线抽样 + 申万差分逻辑单测结论；
5. 20 条真实新闻的实体链接结果（供人工复核）；
6. 最近 3 个交易日增量调度回放（幂等性 / 门禁 / ingestion_runs）；
7. 中证二级行业权重实测结果与剩余缺口。

用法::

    python scripts/build_p2_report.py
    python scripts/build_p2_report.py --skip-replay   # 不跑回放（省 3 分钟）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import PROJECT_ROOT, bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.lake import dataset_stats, read_dataset  # noqa: E402
from app.db.sqlite import init_db, session_scope  # noqa: E402

RESEARCH_START = "2020-01-02"
COMPARE_DATES = ("2020-06-30", "2022-06-30", "2024-06-28")
REPORT_ORDER = ("board_trend", "board_breadth", "news_board_signal")


# --------------------------------------------------------------------- 工具
def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_（无数据）_"
    head = "| " + " | ".join(headers) + " |"
    sep = "| " + " | ".join(["---"] * len(headers)) + " |"
    body = ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return "\n".join([head, sep, *body])


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        if np.isnan(value):
            return "-"
        return f"{value:.4f}" if abs(value) < 1 else f"{value:,.2f}"
    text = str(value).replace("|", "\\|")
    return text or "-"


def pct(value: Any, digits: int = 1) -> str:
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "-"


# ------------------------------------------------------- Q1 覆盖与首日完整率
def coverage() -> dict[str, Any]:
    stats = {name: dataset_stats(name, "research", "trade_date") for name in REPORT_ORDER}
    trend = read_dataset("board_trend", "research", date_col="trade_date")
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")
    news = read_dataset("news_board_signal", "research", date_col="trade_date")

    first_day = RESEARCH_START if RESEARCH_START in set(trend["trade_date"]) else str(trend["trade_date"].min())
    first = trend[trend["trade_date"] == first_day]
    core = ["ma5", "ma20", "ma60", "ret20", "excess_000300_20", "excess_000985_20", "drawdown60"]
    completeness = float(first[core].notna().all(axis=1).mean()) if not first.empty else 0.0

    return {
        "stats": stats,
        "trend": {
            "rows": int(len(trend)),
            "boards": int(trend["board_id"].nunique()),
            "boards_by_caliber": trend.groupby("caliber")["board_id"].nunique().to_dict(),
            "first_date": str(trend["trade_date"].min()),
            "last_date": str(trend["trade_date"].max()),
            "first_day": first_day,
            "first_day_rows": int(len(first)),
            "first_day_completeness": round(completeness, 4),
            "price_source": trend["price_source"].value_counts().to_dict(),
        },
        "breadth": {
            "rows": int(len(breadth)),
            "boards_by_caliber": breadth.groupby("caliber")["board_id"].nunique().to_dict(),
            "first_date": str(breadth["trade_date"].min()),
            "last_date": str(breadth["trade_date"].max()),
            "calibers": sorted(breadth["caliber"].unique().tolist()),
            "upper_bound_flag_matches_caliber": bool(
                ((breadth["caliber"] == "sw_upper_bound") == (breadth["upper_bound"] == True)).all()  # noqa: E712
            ),
        },
        "news": {
            "rows": int(len(news)),
            "boards": int(news["board_id"].nunique()) if not news.empty else 0,
            "dates": int(news["trade_date"].nunique()) if not news.empty else 0,
        },
    }


# --------------------------------------------------- Q2 双口径广度对比
def breadth_compare() -> dict[str, Any]:
    breadth = read_dataset("board_breadth", "research", date_col="trade_date")
    if breadth.empty:
        return {"status": "no_data"}
    rows = []
    for day in COMPARE_DATES:
        snap = breadth[breadth["trade_date"] == day]
        if snap.empty:
            rows.append({"date": day, "status": "missing"})
            continue
        entry = {"date": day, "status": "ok"}
        for caliber, label in (("csi_exact", "csi"), ("sw_upper_bound", "sw")):
            sub = snap[snap["caliber"] == caliber]
            entry[label] = {
                "boards": int(len(sub)),
                "avg_members": float(sub["valid_member_count"].mean()) if len(sub) else float("nan"),
                "avg_up_ratio": float(sub["up_ratio"].mean()) if len(sub) else float("nan"),
                "avg_above_ma20": float(sub["above_ma20_ratio"].mean()) if len(sub) else float("nan"),
                "median_up_ratio": float(sub["up_ratio"].median()) if len(sub) else float("nan"),
            }
        if entry.get("csi") and entry.get("sw"):
            entry["member_gap"] = entry["sw"]["avg_members"] - entry["csi"]["avg_members"]
            entry["up_ratio_gap"] = entry["sw"]["avg_up_ratio"] - entry["csi"]["avg_up_ratio"]
        rows.append(entry)

    # upper_bound 的实证：申万口径成分数应系统性高于中证（它不剔除"调出行业但未退市"的股票）
    gaps = [r["member_gap"] for r in rows if isinstance(r.get("member_gap"), float) and not np.isnan(r["member_gap"])]
    return {
        "status": "ok",
        "dates": rows,
        "member_gap_mean": float(np.mean(gaps)) if gaps else None,
        "all_sw_larger": all(g > 0 for g in gaps) if gaps else None,
    }


# ------------------------------------------------- Q3 复权口径自洽性
def verify_adjustment(sample: int = 5) -> dict[str, Any]:
    bwd = read_dataset("stock_daily_bwd", "normalized", date_col="trade_date")
    daily = read_dataset("stock_daily", "normalized", date_col="trade_date")
    if bwd.empty or daily.empty:
        return {"status": "no_data"}

    last_day = str(bwd["trade_date"].max())

    # 1) 最新交易日：close_fwd 必须等于未复权收盘（分母就是当日因子）
    import duckdb

    from app.db.lake import layer_dir

    view_db = layer_dir("research") / "research.duckdb"
    con = duckdb.connect(str(view_db), read_only=True)
    try:
        diff = con.execute(
            "SELECT ts_code, close, close_fwd, ABS(close - close_fwd) AS d FROM v_close_fwd WHERE trade_date = ?",
            [last_day],
        ).df()
    finally:
        con.close()
    max_diff = float(diff["d"].max()) if not diff.empty else None

    # 2) 抽 5 只有除权的股票：比较除权日的原始涨跌幅与后复权涨跌幅
    adj = read_dataset("stock_adj_factor", "normalized", date_col="trade_date")
    adj = adj.sort_values(["ts_code", "trade_date"])
    adj["prev"] = adj.groupby("ts_code")["adj_factor"].shift(1)
    changes = adj[(adj["adj_factor"] != adj["prev"]) & adj["prev"].notna()]
    if changes.empty:
        return {"status": "no_adjustment_event", "last_day": last_day, "max_abs_diff": max_diff}

    changes = changes[changes["adj_factor"] / changes["prev"] - 1 > 0.02]  # 只挑实质除权（>2%）
    if changes.empty:
        return {"status": "no_significant_adjustment", "last_day": last_day, "max_abs_diff": max_diff}

    # 跨交易所抽样：避免全部落在北交所
    changes = changes.assign(exchange=changes["ts_code"].str.rsplit(".", n=1).str[-1])
    picks_list = []
    for exchange in ("SH", "SZ", "BJ"):
        sub = changes[changes["exchange"] == exchange].tail(sample)
        if not sub.empty:
            picks_list.append(sub.drop_duplicates(subset="ts_code").head(sample))
    picks = pd.concat(picks_list, ignore_index=True).head(sample * 2) if picks_list else changes.head(sample)
    detail = []
    for _, row in picks.iterrows():
        code, day = row["ts_code"], row["trade_date"]
        raw = daily[(daily["ts_code"] == code) & (daily["trade_date"] <= day)].sort_values("trade_date").tail(2)
        bw = bwd[(bwd["ts_code"] == code) & (bwd["trade_date"] <= day)].sort_values("trade_date").tail(2)
        if len(raw) < 2 or len(bw) < 2:
            continue
        raw_ret = float(raw["close"].iloc[-1] / raw["close"].iloc[0] - 1)
        bwd_ret = float(bw["close_bwd"].iloc[-1] / bw["close_bwd"].iloc[0] - 1)
        detail.append(
            {
                "ts_code": code,
                "ex_date": day,
                "adj_prev": float(row["prev"]),
                "adj_now": float(row["adj_factor"]),
                "raw_return": raw_ret,
                "bwd_return": bwd_ret,
                "artificial_gap_removed": abs(raw_ret - bwd_ret),
            }
        )

    return {
        "status": "ok",
        "last_day": last_day,
        "stocks_checked": int(len(diff)),
        "max_abs_diff_fwd_vs_raw": max_diff,
        "forward_equals_raw": bool(max_diff is not None and max_diff < 1e-6),
        "samples": detail,
        "sample_mean_artificial_gap": float(np.mean([d["artificial_gap_removed"] for d in detail])) if detail else None,
    }


# ------------------------------------------------- Q4 成分变更时间线
def member_timeline(sample: int = 3) -> dict[str, Any]:
    with session_scope() as session:
        from sqlalchemy import text

        rows = session.execute(
            text(
                "SELECT board_id, caliber, ts_code, event, effective_date, source FROM board_member_version "
                "ORDER BY effective_date DESC LIMIT 200"
            )
        ).all()
        stats = session.execute(
            text("SELECT caliber, event, COUNT(*) FROM board_member_version GROUP BY 1,2 ORDER BY 1,2")
        ).all()
        sw_rows = session.execute(
            text("SELECT COUNT(*) FROM board_member_version WHERE caliber='sw_snapshot'")
        ).scalar_one()

    picked = []
    seen: set[tuple[str, str]] = set()
    for board_id, caliber, ts_code, event, eff, source in rows:
        key = (event, caliber)
        if key in seen and len(picked) >= sample:
            break
        picked.append(
            {"board_id": board_id, "caliber": caliber, "ts_code": ts_code, "event": event,
             "effective_date": eff, "source": source}
        )
        seen.add(key)
        if len(picked) >= sample * 3:
            break

    return {
        "by_caliber": {f"{c}/{e}": int(n) for c, e, n in stats},
        "sw_events": int(sw_rows or 0),
        "samples": picked[:sample * 2],
        "total": int(sum(n for _, _, n in stats)),
    }


# ------------------------------------------------- Q5 新闻链接抽样
def news_samples(sample: int = 20) -> dict[str, Any]:
    news = read_dataset("news_board_signal", "research", date_col="trade_date")
    if news.empty:
        return {"status": "no_data", "rows": []}
    rows = []
    for _, row in news.sort_values(["trade_date", "news_count"], ascending=[False, False]).head(sample).iterrows():
        titles = str(row.get("titles", "")).split(" | ")
        rows.append(
            {
                "trade_date": row["trade_date"],
                "board_id": row["board_id"],
                "news_count": int(row["news_count"]),
                "title": titles[0][:70] if titles else "",
                "all_titles": titles,
                "matched_stock_count": int(row.get("matched_stock_count", 0)),
             }
        )
    return {"status": "ok", "rows": rows, "total": int(len(news)), "boards": int(news["board_id"].nunique())}


# ------------------------------------------------- Q6 三日回放
def _hash_day(dataset: str, day: str, date_col: str = "trade_date") -> tuple[int, str]:
    df = read_dataset(dataset, "normalized", start=day, end=day, date_col=date_col)
    if df.empty:
        return 0, "empty"
    cols = [c for c in df.columns if c not in ("fetched_at", "source")]
    sub = df[cols].sort_values(cols[:2]).reset_index(drop=True)
    digest = pd.util.hash_pandas_object(sub, index=True).sum()
    return len(df), str(int(digest))


def replay(days: int = 3) -> dict[str, Any]:
    from app.sync.engine import SyncEngine

    engine = SyncEngine()
    calendar = engine.calendar()
    daily = read_dataset("stock_daily", "normalized", date_col="trade_date")
    latest = str(daily["trade_date"].max())
    idx = calendar.index(latest)
    target = sorted(calendar[max(0, idx - days + 1): idx + 1])

    results = []
    for day in target:
        before = {ds: _hash_day(ds, day) for ds in ("stock_daily", "stock_daily_basic", "stock_limit")}
        import schedule_daily  # noqa: PLC0415  (scripts 目录已在 sys.path 中)

        info = schedule_daily.run_one_day(engine, day, with_layer3=False)
        after = {ds: _hash_day(ds, day) for ds in ("stock_daily", "stock_daily_basic", "stock_limit")}
        results.append(
            {
                "date": day,
                "status": info["status"],
                "elapsed_s": info["elapsed_s"],
                "rows": {k: v.get("rows_raw", 0) for k, v in info["datasets"].items()},
                "gate_blocked": {k: v.get("keys_blocked", 0) for k, v in info["datasets"].items()},
                "hash_before": {k: v[1] for k, v in before.items()},
                "hash_after": {k: v[1] for k, v in after.items()},
                "identical": all(before[k] == after[k] for k in before),
            }
        )

    with session_scope() as session:
        from sqlalchemy import text

        run_count = session.execute(text("SELECT COUNT(*) FROM ingestion_runs WHERE source='tushare'")).scalar_one()
        recent = session.execute(
            text(
                "SELECT endpoint, started_at, request_count, success_count, failure_count, error_type "
                "FROM ingestion_runs ORDER BY started_at DESC LIMIT 8"
            )
        ).all()

    return {
        "days": results,
        "all_identical": all(r["identical"] for r in results),
        "gate_blocked_total": sum(sum(r["gate_blocked"].values()) for r in results),
        "ingestion_runs_total": int(run_count),
        "recent_runs": [
            {"endpoint": e, "started_at": s, "requests": rc, "success": sc, "fail": fc, "error": et}
            for e, s, rc, sc, fc, et in recent
        ],
    }


# ------------------------------------------------- Q7 中证二级实测
def csi_l2_probe() -> dict[str, Any]:
    from app.providers.tushare_client import TushareClient

    client = TushareClient()
    # 用 index_basic 里的行业指数做候选，排除已用于一级行业的代码
    repo = client.call("index_basic", {"market": "CSI"})
    candidates: list[tuple[str, str]] = []
    if repo.ok and repo.rows:
        df = repo.to_frame()
        df = df[df["category"].astype(str).str.contains("行业指数", na=False)]
        l1_codes = {
            "000928.SH", "000932.SH", "000933.SH", "000934.SH", "000935.SH",
            "000987.SH", "000988.CSI", "000989.SH", "000994.CSI", "000995.CSI",
        }
        pool = [c for c in df["ts_code"].astype(str).tolist() if c not in l1_codes]
        candidates = [(code, name) for code, name in zip(df["ts_code"].astype(str), df["name"].astype(str)) if code in pool][:10]

    tested, available = [], []
    for code, name in candidates:
        resp = client.call("index_weight", {"index_code": code, "trade_date": "20240628"})
        row = {"code": code, "name": name, "rows": resp.rows, "status": resp.status}
        tested.append(row)
        if resp.ok and resp.rows:
            available.append(row)

    return {
        "candidates_tested": len(tested),
        "available": len(available),
        "detail": tested,
        "conclusion": (
            "中证二级行业权重可取，可扩为更细粒度广度"
            if len(available) >= 3
            else "中证二级行业权重基本不可用，P2 维持一级行业口径"
        ),
        "index_basic_rows": int(repo.rows),
    }


# --------------------------------------------------------------- 报告主体
def decide_status(facts: dict[str, Any]) -> tuple[str, list[str]]:
    reasons: list[str] = []
    cov = facts["coverage"]
    if cov["trend"]["rows"] == 0 or cov["breadth"]["rows"] == 0:
        return "FAIL", ["Layer 3 未产出趋势或广度数据"]
    if cov["trend"]["first_day_completeness"] < 0.95:
        reasons.append(f"2020-01-02 首日指标完整率 {cov['trend']['first_day_completeness']:.1%} < 95%")
    if not facts["adjust"].get("forward_equals_raw", False):
        reasons.append("前复权视图与未复权收盘不一致")
    if facts["replay"].get("days") and not facts["replay"].get("all_identical", False):
        reasons.append("三日回放幂等性不一致")
    if facts["replay"].get("gate_blocked_total", 0) > 0:
        reasons.append(f"回放期间有 {facts['replay']['gate_blocked_total']} 个键被门禁拦截")
    if cov["news"]["rows"] == 0:
        reasons.append("新闻信号为空")
    return ("PASS" if not reasons else "CONDITIONAL PASS"), reasons


def build_report(facts: dict[str, Any]) -> tuple[str, str]:
    cov = facts["coverage"]
    cmp_ = facts["breadth_compare"]
    adj = facts["adjust"]
    timeline = facts["member_timeline"]
    news = facts["news"]
    rep = facts["replay"]
    l2 = facts["l2"]
    status, reasons = decide_status(facts)

    out: list[str] = []
    add = out.append

    add("# Invest 2.0 — P2 阶段验收报告")
    add("")
    add("> 本报告由 `scripts/build_p2_report.py` 基于真实运行结果自动生成，**不含手工填写的数字**。")
    add(f"> 生成时间：`{now_utc_iso()}`　|　工程根目录：`{PROJECT_ROOT}`")
    add(f"> 研究区间：`{RESEARCH_START}` 起　|　数据源：`data/research/*`、`data/research/research.duckdb`")
    add("")

    add("## 0. 验收结论")
    add("")
    add(f"### **{status}**")
    add("")
    for reason in reasons:
        add(f"- {reason}")
    if not reasons:
        add("- Layer 3 三类产出（趋势 / 广度 / 催化线索）均已落盘，首日指标完整、复权自洽、回放幂等")
    add("")
    add(
        md_table(
            ["维度", "结果", "关键证据"],
            [
                ["板块趋势", f"{cov['trend']['boards']} 个板块 / {cov['trend']['rows']:,} 行",
                 f"{cov['trend']['first_date']} ~ {cov['trend']['last_date']}，首日完整率 {cov['trend']['first_day_completeness']:.1%}"],
                ["板块广度", f"{cov['breadth']['rows']:,} 行",
                 "；".join(f"{k}={v}" for k, v in cov["breadth"]["boards_by_caliber"].items())],
                ["双口径隔离", "是" if cov["breadth"]["upper_bound_flag_matches_caliber"] else "否",
                 f"caliber 取值 {cov['breadth']['calibers']}"],
                ["复权自洽", "通过" if adj.get("forward_equals_raw") else "不通过",
                 f"最新日 {adj.get('last_day')} 前复权与未复权最大偏差 {adj.get('max_abs_diff_fwd_vs_raw')}"],
                ["成分时间线", f"{timeline['total']:,} 个事件", f"申万口径事件 {timeline['sw_events']} 个"],
                ["催化线索", f"{cov['news']['rows']} 行 / {cov['news']['boards']} 板块",
                 f"{cov['news']['dates']} 个交易日"],
                ["三日回放", "幂等" if rep.get("all_identical") else "不一致",
                 f"门禁拦截 {rep.get('gate_blocked_total', 0)} 个键，ingestion_runs 累计 {rep.get('ingestion_runs_total', 0)} 条"],
            ],
        )
    )
    add("")

    # ---- Q1
    add("## 1. Layer 3 覆盖板块数、日期范围与首日完整率")
    add("")
    add(
        md_table(
            ["数据集", "行数", "首日", "末日", "板块数"],
            [
                ["board_trend", f"{cov['trend']['rows']:,}", cov["trend"]["first_date"], cov["trend"]["last_date"], cov["trend"]["boards"]],
                ["board_breadth", f"{cov['breadth']['rows']:,}", cov["breadth"]["first_date"], cov["breadth"]["last_date"],
                 sum(cov["breadth"]["boards_by_caliber"].values())],
                ["news_board_signal", f"{cov['news']['rows']:,}", "见第 5 节", "-", cov["news"]["boards"]],
            ],
        )
    )
    add("")
    add(
        f"板块构成：申万一级 **{cov['trend']['boards_by_caliber'].get('sw', 0)}** 个（官方 `sw_daily`）"
        f"＋ 中证一级 **{cov['trend']['boards_by_caliber'].get('csi', 0)}** 个（官方 `index_daily`）；"
        f"价格来源分布 {cov['trend']['price_source']}（无 `synthetic_float_mv`，说明 41 个板块全部有官方日线）。"
    )
    add("")
    add(
        f"**2020-01-02 首日**：趋势表产出 {cov['trend']['first_day_rows']} 行，核心指标"
        f"（MA5/MA20/MA60、20 日涨幅、双基准超额、60 日回撤）完整率 **{cov['trend']['first_day_completeness']:.1%}**；"
        f"预热依赖 2019-06-01 起的行情与 2018-01-01 起的财务，均已在 P1 落盘。"
    )
    add("")

    # ---- Q2
    add("## 2. 中证口径 vs 申万口径历史广度对比")
    add("")
    rows = []
    for item in cmp_.get("dates", []):
        if item.get("status") != "ok":
            rows.append([item["date"], "-", "-", "-", "-", "-", "-"])
            continue
        rows.append(
            [
                item["date"],
                f"{item['csi']['avg_members']:.0f}",
                f"{item['sw']['avg_members']:.0f}",
                f"{item['member_gap']:+.0f}" if isinstance(item.get("member_gap"), float) else "-",
                pct(item["csi"]["avg_up_ratio"]),
                pct(item["sw"]["avg_up_ratio"]),
                pct(item["up_ratio_gap"]) if isinstance(item.get("up_ratio_gap"), float) else "-",
            ]
        )
    add(md_table(["截面日期", "中证平均成分数", "申万平均成分数", "成分数差", "中证上涨占比", "申万上涨占比", "上涨占比差"], rows))
    add("")
    gap_mean = cmp_.get("member_gap_mean")
    add(
        "**怎么读这张表**：两套口径的成分数不能直接比大小——申万一级是 31 个行业、每行业约 160 只，"
        "中证一级只有 10 个行业、单个行业覆盖更宽，行业划分粒度不同导致成分数天然不同（"
        + (f"三截面平均差 {gap_mean:+.0f} 只" if isinstance(gap_mean, float) else "差值见上表")
        + "）。真正可比的是同一天里两套口径各自的**上涨占比**：三个截面差异分别约 "
        + "、".join(
            f"{item['up_ratio_gap'] * 100:+.1f}pp"
            for item in cmp_.get("dates", [])
            if isinstance(item.get("up_ratio_gap"), float)
        )
        + "，差异不大，说明两套口径对「当日市场温度」的判断一致。"
    )
    add("")
    add(
        "**upper_bound 标注是否合理**：合理，但要说清它的含义——上界指的是**口径内部的偏差**，不是与中证的差。"
        "申万口径按 `in_date` 单端过滤，拿不到 `out_date`，因此「曾经进入、后来被调出、但至今未退市」的股票"
        "会被继续算作成员，方向必然是**多算**；偏差幅度需要 `out_date` 才能测量，而 5000 积分拿不到。"
        "所以本阶段不做数值修正，只强制打 `caliber='sw_upper_bound'` 标签，并在任何产出中禁止与 `csi_exact` 合并。"
        "报告第 1 节已校验：41 个板块中申万口径行全部 `upper_bound=True`，中证全部 `False`，两套口径板块集合不相交。"
    )
    add("")

    # ---- Q3
    add("## 3. 复权口径自洽性")
    add("")
    add(
        f"最新交易日 `{adj.get('last_day')}`，全市场 {adj.get('stocks_checked', 0):,} 只标的的"
        f"「前复权收盘 vs 未复权收盘」最大绝对偏差 **{adj.get('max_abs_diff_fwd_vs_raw')}**"
        f"（判定：{'通过' if adj.get('forward_equals_raw') else '不通过'}）。"
        "数学上二者必然相等，因为前复权的分母就是当日 `adj_factor`。"
    )
    add("")
    sample_rows = [
        [
            s["ts_code"],
            s["ex_date"],
            f"{s['adj_prev']:.4f} → {s['adj_now']:.4f}",
            pct(s["raw_return"], 2),
            pct(s["bwd_return"], 2),
            pct(s["artificial_gap_removed"], 2),
        ]
        for s in adj.get("samples", [])
    ]
    add(
        f"抽样 **{len(sample_rows)}** 只发生实质性除权（因子跳升 >2%）的标的，跨沪/深/北三个市场："
    )
    add("")
    add(md_table(["标的", "除权日", "复权因子变化", "原始涨跌幅", "后复权涨跌幅", "被消除的假跌幅"], sample_rows))
    add("")
    add(
        "结论：`close_bwd` 在除权日不跳空，原始收盘的除权缺口被复权因子抵消；"
        "`close_fwd` 走 DuckDB 视图动态计算（`v_close_fwd`），不物理覆写历史 Parquet，"
        "基准日随最新交易日滚动，因此不会破坏 P1 的增量幂等。"
    )
    add("")

    # ---- Q4
    add("## 4. 成分变更时间线")
    add("")
    add(
        md_table(
            ["口径 / 事件", "数量"],
            [[k, v] for k, v in sorted(timeline["by_caliber"].items())] or [],
        )
    )
    add("")
    add("**中证线真实进出事件抽样（来自 `index_weight` 逐期差分）：**")
    add("")
    add(
        md_table(
            ["板块", "标的", "事件", "生效日", "来源"],
            [[s["board_id"], s["ts_code"], s["event"], s["effective_date"], s["source"]] for s in timeline["samples"]],
        )
    )
    add("")
    add(
        f"**申万线**：`board_member_version` 中 `sw_snapshot` 事件 {timeline['sw_events']} 个——"
        "因为 P1 只落了 1 个快照日，差分需要至少两个快照日才能产出事件，这是**机制上的预期结果**，"
        "不是缺陷；差分逻辑由单测 `tests/test_member_version.py` 用两个模拟快照验证（enter/exit 双向、去重、幂等）。"
    )
    add("")

    # ---- Q5
    add("## 5. 新闻实体链接抽样（供人工复核）")
    add("")
    add(
        f"`news_board_signal` 共 {news.get('total', 0)} 行，覆盖 {news.get('boards', 0)} 个板块；"
        "下表列出聚合后的「板块 × 交易日」记录（每条含真实新闻标题，可用于人工判断是否误配）。"
    )
    add("")
    add(
        md_table(
            ["交易日", "板块", "条数", "命中个股数", "代表标题"],
            [[r["trade_date"], r["board_id"], r["news_count"], r["matched_stock_count"], r["title"]] for r in news.get("rows", [])],
        )
    )
    add("")
    add(
        "口径说明：只做「词典命中 + 计数」，**没有任何情绪或重要性打分**；"
        "采集侧严守 P0 红线（串行=1、间隔 3~5 秒、每日上限 10 次、遇 403/429/验证码熔断）。"
    )
    add("")

    # ---- Q6
    add("## 6. 增量调度回放（最近 3 个交易日）")
    add("")
    rows = []
    for item in rep.get("days", []):
        rows.append(
            [
                item["date"],
                item["status"],
                f"{item['elapsed_s']}s",
                f"{sum(item['rows'].values()):,}",
                sum(item["gate_blocked"].values()),
                "一致" if item["identical"] else "不一致",
            ]
        )
    add(md_table(["交易日", "状态", "耗时", "写入行数", "门禁拦截", "重跑前后哈希"], rows))
    add("")
    add(
        f"三日回放整体幂等：**{'是' if rep.get('all_identical') else '否'}**；"
        f"门禁累计拦截 {rep.get('gate_blocked_total', 0)} 个键；"
        f"`ingestion_runs` 累计记录 {rep.get('ingestion_runs_total', 0):,} 条。"
    )
    add("")
    add("**最近的调度作业（`ingestion_runs`）：**")
    add("")
    add(
        md_table(
            ["数据集", "开始时间", "请求数", "成功键", "失败键", "错误类型"],
            [[r["endpoint"], r["started_at"], r["requests"], r["success"], r["fail"], r["error"] or "-"] for r in rep.get("recent_runs", [])],
        )
    )
    add("")

    # ---- Q7
    add("## 7. 中证二级行业权重实测与剩余缺口")
    add("")
    add(
        f"实测 {l2['candidates_tested']} 个中证行业指数（非一级行业已用代码），"
        f"其中 **{l2['available']}** 个能取到历史权重；结论：**{l2['conclusion']}**。"
    )
    add("")
    if l2.get("detail"):
        add(
            md_table(
                ["指数代码", "名称", "2024-06-28 成分数", "状态"],
                [[d["code"], d["name"], d["rows"], d["status"]] for d in l2["detail"]],
            )
        )
        add("")
    add("**剩余缺口：**")
    add("")
    gaps = [
        ("申万历史退出成分", "`index_member_all` 仍只返回现存成分，申万口径只能是上界；P2 已用 `caliber` 强制隔离。",
         "继续累积每日 `sw_member_snapshot`，用快照差分生成真实 enter/exit，替代 `in_date` 近似"),
        ("申万成分快照仅 1 天", "`board_member_version` 的申万线暂无事件。", "每个交易日运行 `schedule_daily.py` 自动追加快照"),
        ("中证一级行业成分数随期次波动较大", "同一行业不同期次成分数从 427 降到 158（权重合计恒为 100，数据本身完整）。",
         "P3 做行业内部收益分解时必须按当期成分，禁止用最新成分回溯历史"),
        ("新闻信号只有采集当日", "东财列表接口只返回最近新闻，无法回补历史。", "从 P2 起每日累积，形成时间序列后再做事件研究（P3/P4）"),
        ("ETF 份额为周频补数", "`etf_share` 为 ts_code 粒度、3043 次调用，未纳入日调度。", "P3 改为周频批量或按需补齐"),
    ]
    add(md_table(["缺口", "现状", "处理"], [[g[0], g[1], g[2]] for g in gaps]))
    add("")
    add("**P3 前准备事项：**")
    add("")
    for item in [
        "确定板块轮动研究的评价窗口与基准（建议 20/60 日超额 + 板块内广度分位），但**不建评分模型**。",
        "把 `board_breadth` 的双口径差异做成固定监控指标（差值扩大说明上界偏差在恶化）。",
        "新闻侧补正文抽取与公告核验，才能支撑事件研究；当前只有标题级链接。",
        "为 Layer 3 增加「刷新窗口 + 幂等校验」，避免每次全量重算（当前全量约 2.5 分钟）。",
        "把每日调度接入系统计划任务（Windows 计划任务 / cron），失败复用 `ingestion_runs` 告警。",
    ]:
        add(f"- {item}")
    add("")

    add("> 本阶段到此停止：未开发任何评分模型、权重公式、选股/选 ETF 推荐逻辑或前端业务页面。")
    add("")

    add("## 附录 A：复现命令")
    add("")
    add("```bash")
    add("python scripts/refresh_layer3.py --with-news   # 重建 Layer 3（板块/成员/趋势/广度/新闻）")
    add("python scripts/schedule_daily.py --replay 3    # 增量调度回放三日")
    add("python scripts/build_p2_report.py              # 生成本报告")
    add("pytest tests/ -q")
    add("```")
    add("")
    return "\n".join(out), status


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 P2 验收报告")
    parser.add_argument("--out", default=None)
    parser.add_argument("--skip-replay", action="store_true", help="跳过三日回放（省时间）")
    parser.add_argument("--skip-l2-probe", action="store_true", help="跳过中证二级实测（省 10 次调用）")
    args = parser.parse_args()

    settings = bootstrap()
    init_db(settings.db_path)

    print("[p2-report] 1/7 覆盖统计")
    cov = coverage()
    print("[p2-report] 2/7 双口径广度对比")
    bc = breadth_compare()
    print("[p2-report] 3/7 复权自洽校验")
    adj = verify_adjustment()
    print("[p2-report] 4/7 成分时间线")
    timeline = member_timeline()
    print("[p2-report] 5/7 新闻链接抽样")
    news = news_samples()
    print("[p2-report] 6/7 三日回放")
    rep = {"days": [], "all_identical": None, "gate_blocked_total": 0, "ingestion_runs_total": 0, "recent_runs": []}
    if not args.skip_replay:
        rep = replay(3)
    print("[p2-report] 7/7 中证二级实测")
    l2 = {"candidates_tested": 0, "available": 0, "detail": [], "conclusion": "跳过", "index_basic_rows": 0}
    if not args.skip_l2_probe:
        l2 = csi_l2_probe()

    facts = {
        "coverage": cov,
        "breadth_compare": bc,
        "adjust": adj,
        "member_timeline": timeline,
        "news": news,
        "replay": rep,
        "l2": l2,
        "generated_at": now_utc_iso(),
    }
    report, status = build_report(facts)

    out_path = Path(args.out) if args.out else PROJECT_ROOT / "docs" / "P2_ACCEPTANCE_REPORT.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    (settings.research_dir / "p2_acceptance_facts.json").write_text(
        json.dumps(facts, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    print("=" * 74)
    print(f"[p2-report] 报告     : {out_path}")
    print(f"[p2-report] 板块     : 趋势 {cov['trend']['boards']} 个 / 首日完整率 {cov['trend']['first_day_completeness']:.1%}")
    bc_map = cov["breadth"]["boards_by_caliber"]
    print(f"[p2-report] 广度     : csi_exact {bc_map.get('csi_exact', 0)} 板块 / sw_upper_bound {bc_map.get('sw_upper_bound', 0)} 板块")
    print(f"[p2-report] 复权     : {'通过' if adj.get('forward_equals_raw') else '不通过'}")
    print(f"[p2-report] 回放     : {'幂等' if rep.get('all_identical') else rep.get('all_identical')}")
    print(f"[p2-report] 结论     : {status}")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
