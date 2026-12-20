"""生成 P8 展示快照（只读输入 → 新表）。

    python scripts/build_p8_snapshot.py
    python scripts/build_p8_snapshot.py --no-shadow   # 只建榜单，不冻结账本

只写 ``data/research/p8_board_rank`` / ``p8_etf_rank`` / ``p8_stock_rank`` /
``p8_dashboard_meta`` 与（可选）``p8_shadow_log``，不触碰任何既有表。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 P8 展示快照")
    parser.add_argument("--no-shadow", action="store_true", help="不追加影子账本")
    parser.add_argument("--full-hist", action="store_true", help="全量重算5年历史分区（日常默认增量仅写当年，零污染历史）")
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--check-idempotent", action="store_true")
    args = parser.parse_args()

    bootstrap()
    from app.research.findings import table_fingerprint
    from app.db.lake import read_dataset
    from app.p8.snapshot import build_snapshots
    from app.p8.cockpit import compute_cockpit
    from app.p8.shadow import freeze
    from app.p8.zone_shadow import backfill as zone_backfill
    from app.p8.zone_shadow import freeze as zone_freeze
    from app.p8.zone_shadow import stats as zone_stats

    started = time.monotonic()
    meta = build_snapshots(persist=True)
    print("=" * 74)
    print(f"[p8] 快照  : 锚点 {meta.get('anchor_date')} / 板块 {meta.get('board_rows')} / "
          f"ETF {meta.get('etf_rows')} / 个股 {meta.get('stock_rows')}")
    print(f"[p8] 可执行: {meta.get('executable_boards')} 个板块有 ETF"
          f"（平均现金空位 {meta.get('cash_slot_share')}）")

    # 价格口径审计（含「谁在消费复权价」的枚举断言）：随每次例行刷新一起跑
    from app.research.price_audit import run_price_audit

    audit = run_price_audit(persist=True)
    consumers = audit.get("consumers") or {}
    print(f"[p8] 价格审计: 消费方 {consumers.get('checked', 0)} 项，"
          f"全部通过={consumers.get('all_ok')}（模块 {', '.join(consumers.get('modules', []))}）")
    for row in consumers.get("rows", []):
        if not row.get("ok"):
            print(f"           ! {row['module']} / {row['consumer']}: {row['detail']}")

    # 驾驶舱快照（P8.5）：透明 5+4 规则，随每日刷新一起生成
    cockpit = compute_cockpit(meta.get("anchor_date"), persist=True)

    # 产业链与细分环节快照（Phase 1）+ 公司深度研究快照（Phase 2）+ 7年实证赔率快照
    from app.research.chains import build_chain_snapshots
    from app.research.commodity import build_commodity_snapshots
    from app.research.company import build_company_snapshots
    from app.research.empirical import build_empirical_snapshots
    from app.research.market_regime import build_market_regime_snapshot

    chains_meta = build_chain_snapshots(meta.get("anchor_date"), persist=True)
    print(f"[p8] 产业链: {chains_meta.get('chains', 0)} 条链 / {chains_meta.get('nodes', 0)} 个环节 / "
          f"{chains_meta.get('stocks', 0)} 只核心股")
    comm_meta = build_commodity_snapshots(meta.get("anchor_date"), persist=True, full_hist=args.full_hist)
    print(f"[p8] 商品周期: {comm_meta.get('status')} / {comm_meta.get('commodities', 0)} 品种 / "
          f"{comm_meta.get('links', 0)} 映射 ({comm_meta.get('trend_mode', 'full')})")
    comp_meta = build_company_snapshots(meta.get("anchor_date"), persist=True, full_hist=args.full_hist)
    print(f"[p8] 公司研究: {comp_meta.get('companies', 0)} 家公司 / 主营覆盖 {comp_meta.get('mainbz_covered', 0)} / "
          f"公告 {comp_meta.get('announcements', 0)} 条 ({comp_meta.get('trend_mode', 'full')})")
    emp_meta = build_empirical_snapshots(meta.get("anchor_date"), persist=True, full_hist=args.full_hist)
    print(f"[p8] 实证赔率: 板块 {emp_meta.get('board', {}).get('boards_evaluated', 0)} / "
          f"个股 {emp_meta.get('stock', {}).get('stocks_evaluated', 0)} ({emp_meta.get('stock_hist_mode', 'full')})")
    regime_meta = build_market_regime_snapshot(meta.get("anchor_date"), persist=True)
    print(f"[p8] 宏观水温: {regime_meta.get('status')} / {regime_meta.get('rows', 0)} 日 / "
          f"最新 {regime_meta.get('latest_date')} ({regime_meta.get('mkt_regime')})")
    from app.research.fundamental_delivery import build_fundamental_delivery_snapshot
    deliv_meta = build_fundamental_delivery_snapshot(meta.get("anchor_date"), persist=True)
    print(f"[p8] 财务兑现: {deliv_meta.get('status')} / {deliv_meta.get('rows', 0)} 季报行 / "
          f"{deliv_meta.get('stocks', 0)} 股 (最新报告期 {deliv_meta.get('latest_end_date')})")
    from app.research.top_risk import build_top_risk_snapshot
    tr_meta = build_top_risk_snapshot(meta.get("anchor_date"), persist=True)
    print(f"[p8] 顶部风险: {tr_meta.get('status')} / {tr_meta.get('rows', 0)} 行 / "
          f"{tr_meta.get('rule_version')} ({tr_meta.get('latest_dist')})")
    print(f"[p8] 驾驶舱: {cockpit.get('status')} / {cockpit.get('rows')} 个板块 / "
          + " ".join(f"{k}{v}" for k, v in (cockpit.get("zone_counts") or {}).items()))

    shadow = {"status": "skipped"}
    zone_shadow = {"status": "skipped"}
    zone_bf = {"status": "skipped"}
    zstats = {"status": "skipped"}
    if not args.no_shadow:
        shadow = freeze(meta.get("anchor_date"))
        print(f"[p8] 影子  : {shadow.get('status')} / 新增 {shadow.get('appended')} 行 / "
              f"当日 {shadow.get('trade_date')}")
        # 状态区账本：先回填历史（20/60 日已到期的），再冻结当日，最后出统计
        zone_bf = zone_backfill(persist=True)
        zone_shadow = zone_freeze(meta.get("anchor_date"))
        zstats = zone_stats(persist=True)
        print(f"[p8] 区间账本: 回填 {zone_bf.get('filled', 0)} 格 / 冻结 {zone_shadow.get('status')} "
              f"/ 样本 {zstats.get('samples', 0)} 天 {zstats.get('days', 0)}")
        # 主力策略前瞻活体账本（双轨去重 + 买卖单边显式成本 + T+1真实开盘价回填）
        from app.p8.strategy_shadow import backfill_strategy_shadow, freeze_strategy_shadow

        s_bf = backfill_strategy_shadow()
        s_fz = freeze_strategy_shadow(meta.get("anchor_date"))
        print(f"[p8] 策略账本: 回填 {s_bf.get('filled', 0)} 格 / 冻结 {s_fz.get('status')} "
              f"(原始+{s_fz.get('appended', 0)} / 独立去重+{s_fz.get('dedup_entries', s_fz.get('dedup_count', 0))})")

    spec = {
        "p8_board_rank": ("research", "trade_date"),
        "p8_etf_rank": ("research", "trade_date"),
        "p8_stock_rank": ("research", "trade_date"),
        "p8_shadow_log": ("research", "trade_date"),
        "p8_cockpit_snapshot": ("research", "trade_date"),
        "p8_zone_shadow_log": ("findings", "trade_date"),
    }
    fps: dict[str, dict] = {}
    for name, (layer, date_col) in spec.items():
        try:
            df = read_dataset(name, layer, date_col=date_col)
        except Exception:  # noqa: BLE001
            continue
        if df.empty:
            continue
        fps[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df))}

    if args.check_idempotent:
        before = dict(fps)
        build_snapshots(persist=True)
        if not args.no_shadow:
            again = freeze(meta.get("anchor_date"))
            print(f"[p8] 影子复跑: {again.get('status')} / 新增 {again.get('appended')} 行")
            again_z = zone_freeze(meta.get("anchor_date"))
            print(f"[p8] 区间复跑: {again_z.get('status')} / 新增 {again_z.get('appended')} 行")
        for name, (layer, date_col) in spec.items():
            try:
                df = read_dataset(name, layer, date_col=date_col)
            except Exception:  # noqa: BLE001
                continue
            if df.empty:
                continue
            fp = table_fingerprint(df)
            if before.get(name, {}).get("fingerprint") != fp:
                print(f"           ! {name} 指纹变化 {before.get(name, {}).get('fingerprint')} -> {fp}")
        print(f"[p8] 幂等  : {list(fps)}")

    print(f"[p8] 耗时  : {time.monotonic() - started:.1f}s")
    print("=" * 74)

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"snapshot": meta, "shadow": shadow, "cockpit": cockpit,
                        "zone_shadow": zone_shadow, "zone_backfill": zone_bf,
                        "zone_stats": zstats, "fingerprints": fps,
                        "price_audit": {"consumers": (audit.get("consumers") or {}),
                                        "role_features": audit.get("role_features"),
                                        "etf_ok": (audit.get("etf") or {}).get("resolver_check")}},
                       ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
