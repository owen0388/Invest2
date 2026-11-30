"""P5 统一刷新入口：新维度 → 诊断矩阵 → 样本外验证 → 逐期归因 → V2 对照。

与 P4 的 ``findings.refresh_findings`` 并列，不替代它：P4 的产出一律不动，
P5 只**追加**自己的表。这样做的好处是 P4 的验收报告与历史产物零改动，
P5 的结论可以逐表追溯。

红线自查（每条都在下面代码里有对应约束）：

* 上游只读：本模块不写 Layer 1~3 的既有表，只新增 ``board_dimension``。
* 不混口径：诊断矩阵同时给 csi_exact 与 sw_upper_bound，但报告分开写。
* 不混层级：L1/L2 分开横截面。
* OOS 只评一次：``splits.assert_screening_scope`` 在筛选函数里强制执行。
"""

from __future__ import annotations

import json
from typing import Any

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset
from .backtest import BtContext
from .composite import evaluate_admission
from .composite_v2 import run_v2
from .diagnostics import compute_diagnostics
from .dimensions import build_dimensions
from .attribution import build_attribution
from .findings import table_fingerprint
from .validation import run_validation

logger = get_logger(__name__)

P5_TABLES = (
    "diagnostic_factors",
    "diagnostic_correlation",
    "validation_oos",
    "validation_random",
    "validation_walkforward",
    "validation_verdict",
    "attribution_periods",
    "attribution_state",
    "attribution_monthly_ir",
    "composite_v2",
    "backtest_v2",
)
# board_dimension 在 research 层，单独取指纹
RESEARCH_TABLES = ("board_dimension",)


def refresh_p5(
    *, persist: bool = True, seeds: int | None = None, skip_dimensions: bool = False,
    run_v2_flag: bool = True,
) -> dict[str, Any]:
    from .splits import RANDOM_SEED_COUNT

    started = now_utc_iso()
    seeds = seeds or RANDOM_SEED_COUNT
    result: dict[str, Any] = {"status": "ok", "generated_at": started, "seeds": seeds}

    # ---- 1) 新维度扩展表 ----
    if skip_dimensions:
        dim_meta: dict[str, Any] = {"status": "skipped"}
    else:
        dim_meta = build_dimensions(persist=persist)
    result["dimensions"] = {k: v for k, v in dim_meta.items() if k != "frame"}

    if dim_meta.get("status") != "ok" and not skip_dimensions:
        result["status"] = "dimension_failed"
        return result

    # ---- 2) 诊断矩阵（IS 段内）----
    diag = compute_diagnostics(persist=persist)
    result["diagnostics"] = diag
    if diag.get("status") != "ok":
        result["status"] = "diagnostics_failed"
        return result

    # ---- 3) 样本外验证 ----
    ctx = BtContext.build(with_etf=False)
    val = run_validation(ctx, persist=persist, seeds=seeds)
    result["validation"] = {
        "status": val.get("status"),
        "decision": val.get("decision"),
        "random": val.get("random"),
        "walk_forward": val.get("walk_forward"),
        "oos": val.get("oos"),
    }

    # ---- 4) 逐期归因 ----
    from .diagnostics import build_diagnostic_panel

    panel, panel_meta = build_diagnostic_panel(clip_is=False)
    attr = build_attribution(ctx, panel, persist=persist) if not panel.empty else {"status": "no_panel"}
    result["attribution"] = attr
    result["panel"] = panel_meta

    # ---- 5) V2 对照 ----
    if run_v2_flag:
        admission = evaluate_admission(read_dataset("signal_stats", "findings"))
        v2 = run_v2(panel=panel, admission=admission, diagnostics=diag, persist=persist)
    else:
        v2 = {"status": "skipped"}
    result["v2"] = v2

    # ---- 6) 指纹 ----
    fps: dict[str, Any] = {}
    if persist:
        for name in P5_TABLES:
            df = read_dataset(name, "findings")
            fps[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df))}
        for name in RESEARCH_TABLES:
            df = read_dataset(name, "research", date_col="trade_date")
            fps[name] = {"fingerprint": table_fingerprint(df), "rows": int(len(df))}
    result["fingerprints"] = fps

    out = layer_dir("findings") / "p5_refresh.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    result["manifest_path"] = str(out)
    logger.info("p5 refresh done: %s", out)
    return result
