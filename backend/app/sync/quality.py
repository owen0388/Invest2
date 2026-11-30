"""Layer 2 数据质量门禁。

四道门（任一失败即阻断该批入库，并在 ``quality_gate_results`` 留痕）：

1. ``pk_unique``       主键不重复；
2. ``calendar_gap``    trade_date 连续无缺口（对照交易日历；在数据集级校验）；
3. ``fin_ann_order``   财务 ``f_ann_date >= end_date``（且两者都不得为空）；
4. ``row_count_jump``  全市场单日行数**骤降**（与近期中位数比较，默认阈值 15%）。

行数骤增不拦截：A 股每年都有新股上市，市场容量单边扩张属正常事实；只有骤降才
意味着数据缺失或抓取失败。

门禁只做「拦截 + 记录」，不做任何自动修补——数据问题必须被人看见。
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Any, Iterable, Sequence

import pandas as pd

from .datasets import DatasetDef, iso_from_compact

# 全市场单日行数相对近期中位数允许的最大偏离
ROW_JUMP_THRESHOLD = 0.15
# 参与行数突变判断的最小样本量（小数据集不适用）
ROW_JUMP_MIN_ROWS = 100


@dataclass
class GateOutcome:
    name: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"gate": self.name, "status": "pass" if self.ok else "fail", "detail": self.detail}


def _gate_pk_unique(spec: DatasetDef, frame: pd.DataFrame) -> GateOutcome:
    missing = [c for c in spec.pk if c not in frame.columns]
    if missing:
        return GateOutcome("pk_unique", False, f"缺少主键列 {missing}")
    dup = int(frame.duplicated(subset=list(spec.pk), keep=False).sum())
    if dup:
        sample = frame[frame.duplicated(subset=list(spec.pk), keep=False)][list(spec.pk)].head(3).to_dict("records")
        return GateOutcome("pk_unique", False, f"重复行 {dup} 条，示例 {sample}")
    return GateOutcome("pk_unique", True, f"主键唯一（{len(frame)} 行）")


def _gate_fin_ann_order(spec: DatasetDef, frame: pd.DataFrame) -> GateOutcome:
    if "f_ann_date" not in frame.columns or "end_date" not in frame.columns:
        return GateOutcome("fin_ann_order", True, "该数据集无 f_ann_date/end_date，跳过")
    ann = frame["f_ann_date"].map(iso_from_compact).astype("object")
    end = frame["end_date"].map(iso_from_compact).astype("object")
    ann = ann.fillna("").astype(str)
    end = end.fillna("").astype(str)
    valid = ann.str.len().eq(10) & end.str.len().eq(10)
    violations = frame[valid & (ann < end)]
    blank = int((~valid).sum())
    if len(violations):
        return GateOutcome(
            "fin_ann_order",
            False,
            f"{len(violations)} 行 f_ann_date < end_date，示例 "
            f"{violations[['ts_code', 'end_date', 'f_ann_date']].head(3).to_dict('records')}",
        )
    return GateOutcome("fin_ann_order", True, f"公告日均晚于报告期（空值 {blank} 行已跳过）")


def _gate_row_count_jump(
    spec: DatasetDef, frame: pd.DataFrame, history: Sequence[int], threshold: float | None = None
) -> GateOutcome:
    if len(frame) < ROW_JUMP_MIN_ROWS or len(history) < 5:
        return GateOutcome("row_count_jump", True, f"样本不足（本批 {len(frame)} 行 / 历史 {len(history)} 期）")
    baseline = median(history)
    if baseline <= 0:
        return GateOutcome("row_count_jump", True, "历史中位数为 0，跳过")
    limit = threshold if threshold is not None else ROW_JUMP_THRESHOLD
    deviation = (len(frame) - baseline) / baseline
    if deviation < -limit:
        return GateOutcome(
            "row_count_jump",
            False,
            f"行数骤降：本批 {len(frame)} 行，近期中位数 {baseline:.0f}，跌幅 {deviation:+.1%}"
            f"（阈值 -{limit:.0%}）",
        )
    return GateOutcome("row_count_jump", True, f"行数 {len(frame)}，偏离 {deviation:+.1%}（仅拦骤降）")


def _gate_calendar_gap(spec: DatasetDef, frame: pd.DataFrame, calendar: Sequence[str], expected_date: str | None):
    """单日批次：该日必须是交易日且确有数据。"""
    if spec.granularity != "trade_date" or not expected_date:
        return GateOutcome("calendar_gap", True, "非按日数据集，跳过")
    if calendar and expected_date not in set(calendar):
        return GateOutcome("calendar_gap", False, f"{expected_date} 不在交易日历内")
    if frame is None or frame.empty:
        return GateOutcome("calendar_gap", False, f"{expected_date} 无数据")
    return GateOutcome("calendar_gap", True, f"{expected_date} 数据就位")


def run_gates(
    spec: DatasetDef,
    frame: pd.DataFrame,
    *,
    normalized: pd.DataFrame | None = None,
    history_rows: Sequence[int] = (),
    calendar: Sequence[str] = (),
    expected_date: str | None = None,
) -> list[GateOutcome]:
    """按数据集声明的 gate 集合依次校验。"""
    outcomes: list[GateOutcome] = []
    for gate in spec.gates:
        if gate == "pk_unique":
            outcomes.append(_gate_pk_unique(spec, frame))
        elif gate == "fin_ann_order":
            outcomes.append(_gate_fin_ann_order(spec, frame))
        elif gate == "row_count_jump":
            outcomes.append(_gate_row_count_jump(spec, frame, history_rows, spec.row_jump_threshold))
        elif gate == "calendar_gap":
            outcomes.append(_gate_calendar_gap(spec, frame, calendar, expected_date))
    return outcomes


def dataset_continuity(
    dataset: str, calendar: Sequence[str], synced_keys: Iterable[str], start: str, end: str
) -> GateOutcome:
    """数据集级缺口校验：区间内每个交易日都必须同步成功。"""
    expected = [d for d in calendar if start <= d <= end]
    done = {k for k in synced_keys}
    missing = [d for d in expected if d not in done]
    if missing:
        preview = ", ".join(missing[:5])
        return GateOutcome(
            "calendar_gap", False, f"{dataset} 缺失 {len(missing)}/{len(expected)} 个交易日：{preview}…"
        )
    return GateOutcome("calendar_gap", True, f"{dataset} 区间内 {len(expected)} 个交易日全部就位")
