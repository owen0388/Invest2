"""Layer 4 统一刷新入口：信号面板 → 分布统计 → 子区间稳定性 → 相关性 → 哈希指纹。

设计要点：

* findings 必须是**可重建的例行程式产物**，不是一次性手算结果。重跑同一份上游数据，
  内容指纹（``content_hash``）必须完全一致；``fetched_at`` 等血缘字段不参与指纹。
* Layer 4 只读上游（research/normalized），**任何情况下不写回** Layer 1~3。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pandas as pd

from ..core.config import get_settings
from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import layer_dir, read_dataset
from .backtest import BtContext, run_all as run_backtest
from .composite import build_composite, evaluate_admission
from .etf_map import build_mapping_snapshot
from .signal_stats import compute_signal_stats
from .signals import build_signal_panel
from .stability import compute_signal_correlation, compute_stability

logger = get_logger(__name__)

# 只把写盘时刻排除在指纹之外。
# 注意：不能顺手把 source/frozen_at 也加进来——那会改变 P4~P8 全部历史表的指纹，
# 让已验收报告里记录的基线对不上。frozen_at 只在冻结时写一次，本身是稳定的。
VOLATILE_COLUMNS = ("fetched_at",)


def table_fingerprint(df: pd.DataFrame) -> str:
    """内容指纹：去掉血缘列后按行排序序列化再 sha256。"""
    if df.empty:
        return hashlib.sha256(b"empty").hexdigest()[:32]
    drop = [c for c in VOLATILE_COLUMNS if c in df.columns]
    frame = df.drop(columns=drop)
    frame = frame.reindex(sorted(frame.columns), axis=1)
    frame = frame.sort_values(list(frame.columns)).reset_index(drop=True)
    payload = frame.to_csv(index=False, float_format="%.10g").encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


def refresh_composite_only(*, persist: bool = True) -> dict[str, Any]:
    """只重算 ``composite``，不碰 P4 的回测与 ETF 映射。

    日更必须走这条路，原因有三：

    1. ``refresh_findings`` 会重跑完整回测（含随机对照），耗时以十分钟计；
    2. 它会重写 ``signal_stats`` / ``backtest_*`` / ``etf_board_map`` 这些
       P4 已验收产物——日更不该动它们；
    3. ``etf_board_map`` 是**每日一份 as-of 快照**，天天跑会累积成多期，
       让下游按 board_id 合并时出现重复行。

    准入集合直接取已落盘的 ``signal_stats``，因此因子与权重仍是 P4 锁定的那一套，
    不会因为日更而悄悄改变。
    """
    panel, panel_meta = build_signal_panel()
    if panel.empty:
        return {"status": panel_meta.get("status", "empty_panel")}
    stats_table = read_dataset("signal_stats", "findings")
    if stats_table.empty:
        return {"status": "no_signal_stats", "note": "需先跑一次完整 refresh_findings"}
    admission = evaluate_admission(stats_table)
    if admission.get("stop") or not admission.get("passed"):
        return {"status": "no_signal_passed", "passed": []}
    meta = build_composite(panel, admission, persist=persist)
    meta["mode"] = "composite_only"
    meta["note"] = "日更只重算复合信号；回测与 ETF 映射保持 P4 验收状态"
    return meta


def refresh_findings(*, persist: bool = True) -> dict[str, Any]:
    started = now_utc_iso()
    panel, panel_meta = build_signal_panel()
    if panel.empty:
        return {"status": panel_meta.get("status", "empty_panel"), "generated_at": started}

    stats_meta = compute_signal_stats(panel, persist=persist)
    stability_meta = compute_stability(persist=persist) if persist else {"status": "skipped"}
    corr_meta = compute_signal_correlation(panel, persist=persist)

    # ---- P4：pooled 准入 → 复合信号 → 回测 ----
    stats_table = read_dataset("signal_stats", "findings")
    admission = evaluate_admission(stats_table)
    composite_meta: dict[str, Any] = {"status": "skipped", "stop": True}
    backtest_meta: dict[str, Any] = {"status": "skipped"}
    etf_meta: dict[str, Any] = {"status": "skipped"}

    if admission.get("stop"):
        # 显式停止：不降阈、不凑数，直接把结论写进 manifest 交给调用方
        composite_meta = {"status": "no_signal_passed", "stop": True, "passed": []}
    else:
        composite_meta = build_composite(panel, admission, persist=persist)
        if composite_meta.get("status") == "ok":
            if persist:
                etf_meta = build_mapping_snapshot(persist=True)
            ctx = BtContext.build(with_etf=persist)
            backtest_meta = run_backtest(ctx, persist=persist)
        elif persist:
            composite_meta["stop"] = True

    fingerprints: dict[str, Any] = {}
    if persist:
        for dataset in (
            "signal_stats",
            "signal_stability",
            "signal_correlation",
            "composite",
            "backtest_summary",
            "backtest_random",
            "backtest_periods",
            "backtest_monthly",
            "etf_board_map",
        ):
            fingerprints[dataset] = {
                "fingerprint": table_fingerprint(read_dataset(dataset, "findings")),
                "rows": int(len(read_dataset(dataset, "findings"))),
            }

    if admission.get("stop"):
        overall = "no_signal_passed"
    elif composite_meta.get("status") == "ok":
        overall = "ok"
    else:
        overall = "partial"
    result = {
        "status": overall,
        "generated_at": started,
        "panel": panel_meta,
        "signal_stats": stats_meta,
        "stability": stability_meta,
        "correlation": corr_meta,
        "admission": admission,
        "composite": composite_meta,
        "etf_map": etf_meta,
        "backtest": backtest_meta,
        "fingerprints": fingerprints,
        "min_events_rule": 30,
        "quantile_rule": {
            "window": panel_meta.get("quantile_window"),
            "min_periods": panel_meta.get("quantile_min_periods"),
            "high": 0.8,
            "low": 0.2,
        },
    }
    out = layer_dir("findings") / "layer4_refresh.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    result["manifest_path"] = str(out)
    logger.info("layer4 refresh done: %s", out)
    return result


def findings_dir() -> str:
    return str(get_settings().findings_dir)
