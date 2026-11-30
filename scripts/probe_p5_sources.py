"""P5 资金维度接口实测：moneyflow / margin_detail / hk_hold 的可用性、覆盖期、缺失率。

P5 指令第 3 节任务 2（修订#3c）要求「先实测权限与覆盖期，再决定」，并把结果写入
``docs/P5_DESIGN.md``。本脚本只做探测，**不落任何业务数据**，结果写 ``data/research/p5_source_probe.json``。

三条纪律：

* ``moneyflow_hsgt`` / ``margin`` 是**汇总级**接口（无个股代码），不能按成分聚合到板块，
  因此**不在探测范围**，也不会被下文任何维度使用。
* ``hk_hold`` 自 2024-08 起港交所停发日频个股明细、改季频——这是**已知的上游事实**，
  探测只负责把真实断档日期与覆盖率报出来，不当 Bug 修、不找替代源绕过。
* 每个接口最多探 3 个采样日 + 1 次区间首尾查询，避免无谓消耗配额。
"""

from __future__ import annotations

import argparse
import json
from typing import Any

import pandas as pd

from _bootstrap import bootstrap

from app.core.config import get_settings

from app.db.lake import layer_dir
from app.providers.tushare_client import TushareClient

# 采样日：覆盖 2019 预热期 / 2020-2022 / 2023 / 2024-08 断档前后 / 最近
SAMPLE_DAYS = ("20190701", "20201231", "20230630", "20240731", "20240930", "20251118")

# 每个接口的「一条记录最少应有哪些字段」——用来判断返回是否被权限截断
EXPECTED_FIELDS: dict[str, tuple[str, ...]] = {
    "moneyflow": ("ts_code", "trade_date", "buy_lg_amount", "net_mf_amount"),
    "margin_detail": ("ts_code", "trade_date", "rzye", "rqyl"),
    "hk_hold": ("ts_code", "trade_date", "vol", "ratio"),
}


def _probe_day(client: TushareClient, api: str, day: str) -> dict[str, Any]:
    resp = client.call(api, {"trade_date": day})
    out: dict[str, Any] = {
        "date": day,
        "status": resp.status,
        "rows": resp.rows,
        "msg": "" if resp.ok else resp.short_msg(),
    }
    if resp.ok and resp.rows:
        df = resp.to_frame()
        out["fields_present"] = [f for f in EXPECTED_FIELDS.get(api, ()) if f in df.columns]
        out["n_codes"] = int(df["ts_code"].nunique()) if "ts_code" in df.columns else 0
    return out


def _probe_span(client: TushareClient, api: str) -> dict[str, Any]:
    """用 ts_code + 起止日期查单只票，拿覆盖区间（比逐日扫便宜得多）。"""
    params = {"ts_code": "000001.SZ", "start_date": "20190601", "end_date": "20261231"}
    resp = client.call(api, params)
    out: dict[str, Any] = {"status": resp.status, "rows": resp.rows, "msg": "" if resp.ok else resp.short_msg()}
    if resp.ok and resp.rows:
        df = resp.to_frame()
        if "trade_date" in df.columns:
            days = sorted(df["trade_date"].astype(str).unique())
            out["first_date"] = days[0]
            out["last_date"] = days[-1]
            out["n_days"] = len(days)
            # 断档检测：相邻交易日间隔 > 10 个自然日即视为断档起点候选
            dt = pd.to_datetime(pd.Series(days), format="%Y%m%d")
            gaps = dt.diff().dt.days
            big = [(days[i - 1], days[i], int(gaps.iloc[i])) for i in range(1, len(days)) if gaps.iloc[i] > 10]
            out["gaps"] = big[:6]
            out["max_gap_days"] = int(gaps.max()) if len(gaps.dropna()) else 0
    return out


def probe(apis: tuple[str, ...] = ("moneyflow", "margin_detail", "hk_hold")) -> dict[str, Any]:
    settings = get_settings()
    client = TushareClient(settings=settings)
    if not client.has_token:
        return {"status": "no_token", "detail": "TUSHARE_TOKEN 未配置"}

    result: dict[str, Any] = {
        "probed_at": pd.Timestamp.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "token_points_hint": "5000 积分档",
        "excluded_apis": {
            "moneyflow_hsgt": "汇总级（无个股代码），禁止用于板块聚合",
            "margin": "汇总级（无个股代码），禁止用于板块聚合",
        },
        "apis": {},
    }
    for api in apis:
        entry = {"days": [], "span": _probe_span(client, api)}
        for day in SAMPLE_DAYS:
            entry["days"].append(_probe_day(client, api, day))
        ok_days = [d for d in entry["days"] if d["rows"] > 0]
        entry["available"] = entry["span"]["rows"] > 0 or bool(ok_days)
        entry["covered_days_sampled"] = len(ok_days)
        entry["missing_days_sampled"] = [d["date"] for d in entry["days"] if d["rows"] == 0]
        result["apis"][api] = entry
    result["request_count"] = client.request_count
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="P5 资金维度接口实测")
    parser.add_argument("--out", default=None, help="输出 JSON 路径")
    args = parser.parse_args()

    bootstrap()
    data = probe()
    path = args.out or str(layer_dir("research") / "p5_source_probe.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, default=str)

    for api, entry in data.get("apis", {}).items():
        span = entry["span"]
        print(
            f"{api:16s} available={entry['available']!s:5s} "
            f"span={span.get('first_date', '-')}~{span.get('last_date', '-')} "
            f"days={span.get('n_days', 0)} max_gap={span.get('max_gap_days', 0)}d "
            f"missing_sampled={entry['missing_days_sampled']}"
        )
    print(f"\nprobe -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
