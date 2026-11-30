"""P6 统一刷新入口：基本面景气维度 → 升级门禁体检 → 换手诊断 → V3 对照。

与 P4/P5 的刷新入口并列，只**追加**自己的表，不动任何已验收产物。
"""

from __future__ import annotations

import json
from typing import Any

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset
from .backtest import BtContext
from .fundamental import build_fundamental
from .findings import table_fingerprint
from .p6_diag import build_p6_panel, compute_p6_diagnostics
from .turnover_diag import run_turnover_diag
from .v3 import run_v3

logger = get_logger(__name__)

P6_TABLES = (
    "p6_diagnostic_factors",
    "p6_diagnostic_corr",
    "p6_turnover_diag",
    "p6_turnover_windows",
    "p6_turnover_periods",
    "composite_v3",
    "p6_backtest_v3",
)
RESEARCH_TABLES = ("board_fundamental",)


def refresh_p6(
    *,
    persist: bool = True,
    seeds: int | None = None,
    skip_fundamental: bool = False,
    skip_v3: bool = False,
) -> dict[str, Any]:
    from .splits import RANDOM_SEED_COUNT

    started = now_utc_iso()
    seeds = seeds or RANDOM_SEED_COUNT
    result: dict[str, Any] = {"status": "ok", "generated_at": started, "seeds": seeds}

    # ---- 1) 基本面景气维度 ----
    if skip_fundamental:
        fund_meta: dict[str, Any] = {"status": "skipped"}
    else:
        fund_meta = build_fundamental(persist=persist)
    result["fundamental"] = {k: v for k, v in fund_meta.items() if k != "frame"}
    if fund_meta.get("status") != "ok" and not skip_fundamental:
        result["status"] = "fundamental_failed"
        return result

    # ---- 2) 升级版门禁体检 ----
    diag = compute_p6_diagnostics(persist=persist)
    result["diagnostics"] = diag
    if diag.get("status") != "ok":
        result["status"] = "diagnostics_failed"
        return result

    # ---- 3) 换手诊断（V1 上做，与门禁无关）----
    ctx = BtContext.build(with_etf=False)
    turnover = run_turnover_diag(ctx, persist=persist, seeds=seeds)
    result["turnover"] = {k: v for k, v in turnover.items() if k != "rows"}
    result["turnover_rows"] = turnover.get("rows")

    # ---- 4) V3（无新因子过门则跳过）----
    if skip_v3:
        v3_meta: dict[str, Any] = {"status": "skipped", "reason": "命令行指定跳过"}
    else:
        panel, panel_meta = build_p6_panel(clip_is=False)
        if panel.empty:
            v3_meta = {"status": "skipped", "reason": f"面板不可用：{panel_meta.get('status')}"}
        else:
            v3_meta = run_v3(
                panel=panel,
                gate=diag.get("qualified") or {},
                persist=persist,
                seeds=seeds,
                buffer_enabled=bool(turnover.get("decomposition")),
            )
    result["v3"] = v3_meta

    # ---- 5) 指纹 ----
    fps: dict[str, Any] = {}
    if persist:
        for name in P6_TABLES:
            try:
                df = read_dataset(name, "findings")
            except Exception:  # noqa: BLE001 - 表可能尚未生成
                continue
            fps[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df))}
        for name in RESEARCH_TABLES:
            df = read_dataset(name, "research", date_col="trade_date")
            fps[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df))}
    result["fingerprints"] = fps

    out = layer_dir("findings") / "p6_refresh.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    result["manifest_path"] = str(out)
    logger.info("p6 refresh done: %s", out)
    return result
