"""Layer 3 刷新幂等校验：重算前后同一窗口的内容哈希必须一致。

为什么单独做：趋势/广度是「按年分区 + 主键合并写」，同一天重算会走 ``drop_duplicates(keep='last')``
再整年重写。只要有任何新增列、随机值、时间戳落入数据区，重算后的内容就会变——这类漂移不会
报错，只会让「昨天的结论」和「今天的结论」悄悄不一致。用哈希把它变成可断言的检查。
"""

from __future__ import annotations

import hashlib
from typing import Any

import pandas as pd

from ..db.lake import read_dataset

VOLATILE_COLUMNS = ("fetched_at",)


def window_fingerprint(dataset: str, start: str, end: str, layer: str = "research") -> dict[str, Any]:
    """窗口内内容哈希（剔除血缘字段，按行排序）。"""
    df = read_dataset(dataset, layer, date_col="trade_date")
    if df.empty:
        return {"dataset": dataset, "rows": 0, "fingerprint": hashlib.sha256(b"empty").hexdigest()[:32]}
    sub = df[(df["trade_date"] >= start) & (df["trade_date"] <= end)].copy()
    if sub.empty:
        return {"dataset": dataset, "rows": 0, "fingerprint": hashlib.sha256(b"empty").hexdigest()[:32]}
    drop = [c for c in VOLATILE_COLUMNS if c in sub.columns]
    sub = sub.drop(columns=drop).reindex(sorted(sub.columns), axis=1)
    sub = sub.sort_values(list(sub.columns)).reset_index(drop=True)
    payload = sub.to_csv(index=False, float_format="%.10g").encode("utf-8")
    return {
        "dataset": dataset,
        "rows": int(len(sub)),
        "fingerprint": hashlib.sha256(payload).hexdigest()[:32],
        "start": start,
        "end": end,
    }


def compare_windows(pairs: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    diffs = [
        {"dataset": before["dataset"], "before": before["fingerprint"], "after": after["fingerprint"],
         "rows_before": before["rows"], "rows_after": after["rows"]}
        for before, after in pairs
        if before["fingerprint"] != after["fingerprint"] or before["rows"] != after["rows"]
    ]
    return {"identical": not diffs, "diffs": diffs}
