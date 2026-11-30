"""复权因子拼接的**唯一**正确姿势。

为什么单独一个模块
------------------
``adj_factor`` 是**累计因子**（例如某 ETF 为 3.2）。左连接后若直接
``fillna(1.0)``，缺失那天价格会瞬间从 3.2× 掉回 1.0× —— 制造一段凭空的
-69% 假暴跌，再在次日「涨回来」。这个错误曾经散布在 ``adjust.py`` /
``etf_map.py`` / ``zone_shadow.py`` 三处，而 ``p7_engine`` 和 ``snapshot.py``
里是正确的 ``groupby().ffill()`` —— 同一件事四种写法，迟早出错。

统一为：
1. 先按 ``(标的, 日期)`` 升序排序；
2. 按标的 ``ffill``（用当日之前的最后一个已知因子）；
3. 仍为空的用 ``bfill``（区间起点早于首个因子日时，用之后的第一个已知因子）；
4. 只有**整段都没有因子**的标的才兜底 1.0（例如从未取到复权数据）。
"""

from __future__ import annotations

import pandas as pd

FACTOR = "adj_factor"


def attach_adj_factor(
    daily: pd.DataFrame,
    adj: pd.DataFrame,
    *,
    code_col: str = "ts_code",
    date_col: str = "trade_date",
    factor_col: str = FACTOR,
) -> pd.DataFrame:
    """把累计复权因子拼到日线上，按标的补断档。

    参数 ``daily`` 至少含 ``code_col`` / ``date_col``；``adj`` 至少含
    ``code_col`` / ``date_col`` / ``factor_col``。返回新 DataFrame（已排序）。
    """
    if daily.empty:
        return daily.copy()

    out = daily.copy()
    if adj is None or adj.empty:
        out[factor_col] = 1.0
        return out.sort_values([code_col, date_col]).reset_index(drop=True)

    right = adj[[code_col, date_col, factor_col]].copy()
    right[date_col] = right[date_col].astype(str)
    out[date_col] = out[date_col].astype(str)

    out = out.merge(right, on=[code_col, date_col], how="left")
    out = out.sort_values([code_col, date_col], kind="mergesort")

    grouped = out.groupby(code_col, observed=True)[factor_col]
    out[factor_col] = grouped.ffill()
    out[factor_col] = out.groupby(code_col, observed=True)[factor_col].bfill()
    out[factor_col] = pd.to_numeric(out[factor_col], errors="coerce")
    # 走到这里仍为空 = 该标的整段都没有任何因子，只能兜底 1.0（真正的"缺失"）
    out["_adj_fallback"] = out[factor_col].isna()
    out[factor_col] = out[factor_col].fillna(1.0)
    return out.reset_index(drop=True)


def last_factor_per_code(adj: pd.DataFrame, *, code_col: str = "ts_code",
                         date_col: str = "trade_date", factor_col: str = FACTOR) -> pd.Series:
    """取每个标的**截至该表末日**的最后一个已知因子（用于单日截面）。

    比 ``attach_adj_factor`` 更轻：只保留最后一行的因子，适合「只取当日一行」
    的场景（例如 ``zone_shadow`` 冻结当日 ETF 复权价）。
    """
    if adj is None or adj.empty:
        return pd.Series(dtype=float)
    tmp = adj[[code_col, date_col, factor_col]].copy()
    tmp[date_col] = tmp[date_col].astype(str)
    tmp = tmp.sort_values([code_col, date_col], kind="mergesort")
    tmp[factor_col] = pd.to_numeric(tmp[factor_col], errors="coerce")
    tmp = tmp.dropna(subset=[factor_col])
    return tmp.groupby(code_col, observed=True)[factor_col].last()
