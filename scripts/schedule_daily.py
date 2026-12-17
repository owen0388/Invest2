"""每日增量调度入口（本机无常驻服务，按命令行触发）。

一条命令完成「Layer 2 增量 → 质量门禁 → 申万成分快照 → Layer 3 刷新」：

    python scripts/schedule_daily.py                 # 处理最近一个已发布交易日
    python scripts/schedule_daily.py --date 2026-11-24
    python scripts/schedule_daily.py --replay 3      # 回放最近 3 个交易日（幂等性验证）

约束：
* 只处理「已发布数据」的交易日（当日 15:00 前当日行情尚未入库，会记为 empty 待下次补）；
* 每个数据集按 P1 的 ``sync_state`` 幂等机制写入，重复执行不产生重复数据；
* 全过程写入 ``ingestion_runs``，失败会体现在返回码与 JSON 清单里。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.sqlite import init_db  # noqa: E402
from app.research.runner import refresh_all  # noqa: E402
from app.sync.engine import SyncEngine  # noqa: E402

# 需要每日增量的数据集（ts_code 粒度的 etf_share 按周补，不放进日调度）
DAILY_DATASETS = (
    "stock_daily",
    "stock_adj_factor",
    "stock_daily_basic",
    "stock_limit",
    # P5 资金维度：board_dimension 每日重算依赖这两个个股级接口。
    # hk_hold 不进日更——2024-08 起港交所改季频，且本阶段不回补（见 docs/P5_DESIGN.md §3.1）
    "moneyflow",
    "margin_detail",
    # 板块行情/广度的价格来源：没有指数序列，board_trend 根本推进不了
    # （曾漏掉这两个，结果 stock_daily 已到当日、board_trend 却停在前两天）
    "index_daily",
    "sw_daily",
    "etf_daily",
    "etf_nav",
    "etf_adj_factor",
)

# 排雷与风控基础表（停牌 / 更名 ST / 上市退市状态 / 业绩预告），按当年增量同步
RISK_DATASETS = (
    "stock_suspend",
    "stock_namechange",
    "stock_basic",
    "fin_forecast",
)


def _latest_data_date(engine: SyncEngine) -> str:
    from app.db.lake import read_dataset

    daily = read_dataset("stock_daily", "normalized", date_col="trade_date")
    return str(daily["trade_date"].max()) if not daily.empty else "unknown"


def _shift_days(day: str, days: int, calendar: list[str]) -> str:
    idx = calendar.index(day) if day in calendar else len(calendar) - 1
    return calendar[max(0, min(len(calendar) - 1, idx + days))]


def run_one_day(
    engine: SyncEngine,
    day: str,
    *,
    with_layer3: bool = True,
    lookback_days: int = 45,
    with_findings: bool = False,
    composite_only: bool = False,
    with_p5: bool = False,
    with_p6: bool = False,
    with_p8: bool = False,
) -> dict:
    started = time.monotonic()
    result: dict = {"date": day, "datasets": {}, "started_at": now_utc_iso()}

    for dataset in DAILY_DATASETS:
        summary = engine.run(dataset, day, day, force=True)
        result["datasets"][dataset] = summary.to_dict()

    # 两融明细是 T+1 盘前才披露：日更当天抓 T 日大概率是空，而空结果一旦被标记
    # 就不会再重试，导致 board_dimension 的融资分位在最近几天直接变成 NaN。
    # 每次日更顺带回补最近 3 个交易日（force 覆盖之前的空结果）。
    try:
        _cal = engine.calendar()
        if day in _cal:
            pos = _cal.index(day)
            catchup = _cal[max(0, pos - 2): pos + 1]
            result["margin_catchup"] = {}
            for d in catchup:
                result["margin_catchup"][d] = engine.run(
                    "margin_detail", d, d, force=True
                ).to_dict()
    except Exception as exc:  # noqa: BLE001 - 回补失败不阻断主链路
        result["margin_catchup_error"] = f"{type(exc).__name__}: {exc}"

    for dataset in RISK_DATASETS:
        try:
            summary = engine.run(dataset, day, day, force=True)
            result["datasets"][dataset] = summary.to_dict()
        except Exception as exc:  # noqa: BLE001 - 排雷辅助表异常不阻断主行情链路
            result["datasets"][dataset] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

    # 商品期货主连日更（5 大交易所 × 最近 3 个交易日，仅 ~1.2 秒，零污染历史年份）
    try:
        from app.research.commodity import sync_commodity_futures

        result["commodity_futures"] = sync_commodity_futures(day, recent_days=3)
    except Exception as exc:  # noqa: BLE001 - 期货增量异常不阻断股票主链路
        result["commodity_futures_error"] = f"{type(exc).__name__}: {exc}"

    # 季报自动保鲜：若当年已过季报窗口（4/8/10 月后）且 fin_indicator 落后，自动增量补齐当年季报（VIP 接口约 5 秒）
    try:
        from app.db.lake import read_dataset

        yr_s = day[:4]
        mm = int(day[5:7])
        want_q = f"{yr_s}-09-30" if mm >= 11 else (f"{yr_s}-06-30" if mm >= 9 else (f"{yr_s}-03-31" if mm >= 5 else ""))
        if want_q:
            fi = read_dataset("fin_indicator", "normalized", start=f"{yr_s}-01-01", date_col="end_date")
            has_q = (not fi.empty) and (fi["end_date"].astype(str) == want_q).sum() >= 1000
            if not has_q:
                for fds in ("fin_indicator", "fin_cashflow"):
                    result["datasets"][fds] = engine.run(fds, f"{yr_s}0101", day.replace("-", ""), force=True).to_dict()
    except Exception as exc:  # noqa: BLE001
        result["fin_catchup_error"] = f"{type(exc).__name__}: {exc}"

    from app.sync.reference import rebuild_delist_info, rebuild_st_intervals, snapshot_sw_members as snap

    result["snapshot"] = snap(day)
    try:
        result["st_intervals"] = rebuild_st_intervals()
        result["delist_info"] = rebuild_delist_info()
    except Exception as exc:  # noqa: BLE001
        result["risk_rebuild_error"] = f"{type(exc).__name__}: {exc}"

    # 后复权表（stock_daily_bwd）是 board_breadth / board_trend 的价格来源，
    # 它不跟着 stock_daily 自动更新；不补这一步，广度会算出「0 个有效成分」，
    # 表现为 above_ma20_ratio 全 NaN，驾驶舱的广度条件直接失效。
    from app.research.adjust import materialize_close_bwd

    _cal = engine.calendar()
    if day in _cal:
        result["close_bwd"] = materialize_close_bwd(
            start=_shift_days(day, -60, _cal), end=day
        )

    if with_layer3:
        calendar = engine.calendar()
        start = _shift_days(day, -lookback_days, calendar) if day in calendar else day
        result["layer3"] = refresh_all(start=start, end=day, with_news=False)

        # 维度层（估值/拥挤/资金分位）不在 refresh_all 里，必须单独补：
        # 驾驶舱 5+4 规则全靠 q_pb / q_ep / q_dv / q_amt_share / q_mf，
        # 少这一天整块判定就会退化（条件恒为 False）。
        if day in calendar:
            from app.research.dimensions import refresh_dimension_days

            result["dimension"] = refresh_dimension_days([day])
        if with_findings:
            # Layer 4 只在 Layer 3 刷新成功后重算，保证 findings 与上游同源。
            # 日更走 composite_only：不重跑回测、不重写 P4 已验收产物。
            if composite_only:
                from app.research.findings import refresh_composite_only
                from app.research.turnover_diag import refresh_w_buffer_only

                result["layer4"] = refresh_composite_only()
                result["w_buffer"] = refresh_w_buffer_only()
            else:
                from app.research.findings import refresh_findings

                result["layer4"] = refresh_findings()
                if with_p5:
                    # P5 依赖 Layer 4（signal_stats / composite / backtest）与 Layer 3，
                    # 因此必须排在 layer4 之后；它只追加自己的表，不回写 P4 产物
                    from app.research.p5 import refresh_p5

                    result["p5"] = refresh_p5()
                if with_p6:
                    # P6 依赖 Layer 3（board_fundamental 由自己建）与 Layer 4 的 composite，
                    # 排在最后；同样只追加自己的表
                    from app.research.p6 import refresh_p6

                    result["p6"] = refresh_p6()

        if with_p8:
            # P8 只读快照 + 影子账本冻结：排在所有上游之后，
            # 保证冻结下来的是「当天完整口径」的状态
            from app.p8.snapshot import build_snapshots
            from app.p8.shadow import freeze

            snap = build_snapshots(persist=True)
            result["p8_snapshot"] = snap

            # P8.5 驾驶舱：先算 5+4 判定，再冻结状态区账本（只增不改），
            # 最后回填已满 20/60 个交易日的历史记录
            from app.p8.cockpit import compute_cockpit
            from app.p8.zone_shadow import backfill as zone_backfill
            from app.p8.zone_shadow import freeze as zone_freeze
            from app.p8.zone_shadow import stats as zone_stats

            anchor = snap.get("anchor_date")
            result["p8_cockpit"] = compute_cockpit(anchor, persist=True)
            from app.research.chains import build_chain_snapshots
            from app.research.company import build_company_snapshots
            from app.research.empirical import build_empirical_snapshots

            result["p8_chains"] = build_chain_snapshots(anchor, persist=True)
            result["p8_companies"] = build_company_snapshots(anchor, persist=True)
            result["p8_empirical"] = build_empirical_snapshots(anchor, persist=True)
            result["p8_shadow"] = freeze(anchor)
            result["p8_zone_backfill"] = zone_backfill(persist=True)
            result["p8_zone_shadow"] = zone_freeze(anchor)
            result["p8_zone_stats"] = zone_stats(persist=True)

    result["elapsed_s"] = round(time.monotonic() - started, 1)
    result["status"] = "ok" if all(v["status"] in ("ok", "partial") for v in result["datasets"].values()) else "partial"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="每日增量调度（Layer2 → 门禁 → 快照 → Layer3）")
    parser.add_argument("--date", default=None, help="指定交易日 YYYY-MM-DD")
    parser.add_argument("--replay", type=int, default=0, help="回放最近 N 个交易日")
    parser.add_argument("--skip-layer3", action="store_true")
    parser.add_argument(
        "--findings",
        choices=("never", "auto", "composite", "always"),
        default="auto",
        help="Layer 4 刷新：auto=周五全量/其余日只算 composite，"
             "composite=只重算复合信号（日更用），always=全量（含回测），never=不刷",
    )
    parser.add_argument(
        "--p5",
        choices=("never", "auto", "always"),
        default="auto",
        help="P5 刷新时机（新维度/诊断矩阵/样本外验证/V2）：auto=仅周五且跟随 Layer 4，"
             "always=每次 Layer 4 之后，never=不刷",
    )
    parser.add_argument(
        "--p8",
        choices=("never", "always"),
        default="never",
        help="P8 展示快照与影子账本：always=每次（只追加，幂等）；never=不跑",
    )
    parser.add_argument(
        "--p6",
        choices=("never", "auto", "always"),
        default="auto",
        help="P6 刷新时机（基本面景气/升级门禁/换手诊断/V3）：auto=仅周五且跟随 Layer 4，"
             "always=每次，never=不刷",
    )
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args()

    settings = bootstrap()
    init_db(settings.db_path)
    engine = SyncEngine(settings=settings)
    calendar = engine.calendar()
    if not calendar:
        print("[schedule] 交易日历为空，请先同步 trade_cal")
        return 2

    latest = _latest_data_date(engine)
    if args.replay:
        days = []
        cursor = latest
        for _ in range(args.replay):
            days.append(cursor)
            cursor = _shift_days(cursor, -1, calendar)
        days = sorted(days)
    elif args.date:
        days = [args.date]
    else:
        days = [latest]

    out_dir = Path(args.out_dir) if args.out_dir else settings.raw_dir / "schedule_runs"
    out_dir.mkdir(parents=True, exist_ok=True)

    results = []
    print(f"[schedule] 处理交易日：{days}（最新已发布数据日 {latest}）")
    for day in days:
        if day not in calendar:
            print(f"[schedule] 跳过非交易日 {day}")
            continue
        weekday = datetime.strptime(day, "%Y-%m-%d").weekday()
        if args.findings == "always":
            want_findings, want_composite_only = True, False
        elif args.findings == "composite":
            want_findings, want_composite_only = True, True
        elif args.findings == "auto":
            # 周五做全量（回测/门槛重检），其余日期只重算 composite
            want_findings, want_composite_only = True, weekday != 4
        else:
            want_findings, want_composite_only = False, False
        want_p5 = args.p5 == "always" or (args.p5 == "auto" and weekday == 4)
        want_p6 = args.p6 == "always" or (args.p6 == "auto" and weekday == 4)
        info = run_one_day(
            engine,
            day,
            with_layer3=not args.skip_layer3,
            with_findings=want_findings and not args.skip_layer3,
            composite_only=want_composite_only,
            with_p5=want_p5 and not args.skip_layer3,
            with_p6=want_p6 and not args.skip_layer3,
            with_p8=args.p8 == "always",
        )
        results.append(info)
        gate_fail = sum(v.get("keys_blocked", 0) for v in info["datasets"].values())
        print(
            f"  {day}: {info['status']}  数据集={len(info['datasets'])}  "
            f"写入行={sum(v.get('rows_raw', 0) for v in info['datasets'].values()):,}  "
            f"门禁拦截={gate_fail}  耗时={info['elapsed_s']}s"
        )

    payload = {"generated_at": now_utc_iso(), "latest_data_date": latest, "runs": results}
    out_path = out_dir / f"schedule_{now_utc_iso().replace(':', '').replace('-', '')}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[schedule] 清单 -> {out_path}")
    return 0 if all(r["status"] == "ok" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
