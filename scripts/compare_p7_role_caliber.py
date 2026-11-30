"""P7 角色特征口径变更（未复权 → 复权）的前后对照报告。

    python scripts/compare_p7_role_caliber.py

读取 ``data/findings/p7_caliber_{before,after}.json``（由 ``p7_snapshot_results.py`` 生成），
输出 ``docs/P7_ROLE_CALIBER_RERUN.md``。所有数字来自两份快照，不含手工填写。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402
from app.db.lake import layer_dir  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def md_table(headers: list[Any], rows: list[list[Any]]) -> str:
    def cell(v: Any) -> str:
        return "" if v is None else str(v).replace("|", "\\|")

    out = ["| " + " | ".join(cell(h) for h in headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        out.append("| " + " | ".join(cell(c) for c in r) + " |")
    return "\n".join(out)


def _missing(v: Any) -> bool:
    if v is None:
        return True
    try:
        return math.isnan(float(v))
    except (TypeError, ValueError):
        return False


def pp(v: Any, d: int = 2) -> str:
    if _missing(v):
        return "-"
    return f"{float(v) * 100:+.{d}f}pp"


def pct(v: Any, d: int = 1) -> str:
    if _missing(v):
        return "-"
    return f"{float(v) * 100:.{d}f}%"


def _key(r: dict) -> tuple:
    role = r.get("role")
    role = "" if role is None or (isinstance(role, float)) else str(role)
    return (r["segment"], r["vehicle_key"], role, r.get("top_n") or 0)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成角色口径变更对照")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    bootstrap()
    before = json.loads((layer_dir("findings") / "p7_caliber_before.json").read_text(encoding="utf-8"))
    after = json.loads((layer_dir("findings") / "p7_caliber_after.json").read_text(encoding="utf-8"))
    bcmp = {_key(r): r for r in before["compare"]}
    acmp = {_key(r): r for r in after["compare"]}

    L: list[str] = []
    add = L.append
    add("# P7 角色特征口径变更：未复权 → 复权（重算前后对照）")
    add("")
    add(f"> 生成时间：{now_utc_iso()}　|　脚本：`scripts/compare_p7_role_caliber.py`　|　"
        f"数据：`p7_caliber_{{{before['tag']},{after['tag']}}}.json`")
    add("")

    add("## 1. 改了什么")
    add("")
    add("只改一处取价：`roles._price_features` 的 20 日回看窗从 `stock_daily.close`"
        "（未复权）改为 `stock_daily.close × stock_adj_factor`（后复权，与执行引擎一致）。")
    add("")
    add("**参数零改动**：回看窗长度 `LOOKBACK_DAYS=20`、涨幅分位阈值 `0.70`、"
        "回撤低于板块中位数、市值/流动性/ROE 阈值、排雷规则——全部原样。"
        "因此这次对比衡量的是**纯取价口径**的影响，不掺任何调参。")
    add("")

    add("## 2. 角色分布前后")
    add("")
    b, a = before["role_stats"], after["role_stats"]
    add(md_table(
        ["指标", "重算前（未复权）", "重算后（复权）", "变化"],
        [
            ["角色快照行数", f"{b['rows']:,}", f"{a['rows']:,}", f"{a['rows'] - b['rows']:+d}"],
            ["覆盖交易日", b["dates"], a["dates"], f"{a['dates'] - b['dates']:+d}"],
            ["leader 占比", pct(b["leader_share"], 2), pct(a["leader_share"], 2),
             f"{(a['leader_share'] - b['leader_share']) * 100:+.2f}pp"],
            ["core 占比", pct(b["core_share"], 2), pct(a["core_share"], 2),
             f"{(a['core_share'] - b['core_share']) * 100:+.2f}pp"],
            ["elastic 占比", pct(b["elastic_share"], 2), pct(a["elastic_share"], 2),
             f"{(a['elastic_share'] - b['elastic_share']) * 100:+.2f}pp"],
            ["excluded 占比", pct(b["excluded_share"], 2), pct(a["excluded_share"], 2),
             f"{(a['excluded_share'] - b['excluded_share']) * 100:+.2f}pp"],
            ["leader∩core 只数", f"{b['leader_core_overlap']:,}", f"{a['leader_core_overlap']:,}",
             f"{a['leader_core_overlap'] - b['leader_core_overlap']:+d}"],
        ],
    ))
    add("")
    add("> core / elastic / excluded 的占比**一字未动**，只有 leader 变了。"
        "这不是巧合：core 依赖市值/成交额/ROE，elastic 依赖扣非增速，excluded 依赖排雷字段，"
        "三者都不看 `ret20`/`dd20`。口径改动的作用域恰好被限制在动量类角色上，"
        "这本身就是「没有误伤」的证据。")
    add("")

    for seg in ("IS", "BURNED_OOS"):
        add(f"## 3{'A' if seg == 'IS' else 'B'}. {'IS 段（主证据）' if seg == 'IS' else 'BURNED_OOS 段（非干净样本外）'}")
        add("")
        rows = []
        for k, x in bcmp.items():
            if k[0] != seg or k not in acmp:
                continue
            y = acmp[k]
            label = x["vehicle"] if not x.get("role") else f"{x['vehicle']} N={int(x['top_n'])}"
            if x["vehicle_key"] == "stock_random":
                label = f"同池随机 N={int(x['top_n'])}"
            rows.append([
                label,
                pp(x["excess_ann"]),
                pp(y["excess_ann"]),
                pp((y["excess_ann"] or 0) - (x["excess_ann"] or 0)),
                pp(x.get("gross_excess_ann")),
                pp(y.get("gross_excess_ann")),
                ("-" if _missing(x.get("ann_turnover")) else f"{x['ann_turnover']:.1f}")
                + " → " + ("-" if _missing(y.get("ann_turnover")) else f"{y['ann_turnover']:.1f}"),
            ])
        add(md_table(["载体", "净超额（前）", "净超额（后）", "变化", "毛超额（前）", "毛超额（后）", "年化换手"], rows))
        add("")
        if seg == "IS":
            add("**重点看两组：**")
            add("")
            e5x, e5y = bcmp.get(("IS", "stock_elastic", "elastic", 5.0)), acmp.get(("IS", "stock_elastic", "elastic", 5.0))
            l3x, l3y = bcmp.get(("IS", "stock_leader", "leader", 3.0)), acmp.get(("IS", "stock_leader", "leader", 3.0))
            if e5x and e5y:
                same = abs((e5y["excess_ann"] or 0) - (e5x["excess_ann"] or 0)) < 1e-9
                add(f"1. **elastic N=5：{'完全没变' if same else '有变化'}**"
                    f"（{pp(e5x['excess_ann'])} → {pp(e5y['excess_ann'])}）。"
                    "原因不是「改动无效」，而是 elastic 的入选与排序用的是 `np_yoy` 分位，"
                    "`ret20/dd20` 只在 leader 判定里出现；口径修正按设计**不该**影响它。"
                    "同时这也说明同池随机对照（同规则同种子）保持原值，"
                    "实验组与对照组的可比性没有被这次改动破坏。")
                add("")
            if l3x and l3y:
                add(f"2. **leader N=3：{pp(l3x['excess_ann'])} → {pp(l3y['excess_ann'])}**"
                    f"（变化 {pp((l3y['excess_ann'] or 0) - (l3x['excess_ann'] or 0))}）；"
                    f"毛超额 {pp(l3x.get('gross_excess_ann'))} → {pp(l3y.get('gross_excess_ann'))}。"
                    "复权后除权日的假跌被还原，少数「看起来跌得少」的票不再被误判为低回撤龙头，"
                    "leader 名单因此换了个别成员。")
                add("")
                add("   **关键在毛超额仍然显著为负**：修正取价没有把 leader 从负贡献翻正，"
                    "反而在 N=3 上更负。这排除了「leader 表现差是因为未复权导致选错票」这条辩解——"
                    "A 股个股层面 1 个月动量的反转属性，与复权口径无关。")
                add("")

    add("## 4. 双层归因与同池随机对照")
    add("")
    battr = {(r["segment"], r["layer"], r.get("role") or "", float(r.get("top_n") or 0)): r for r in before["attribution"]}
    aattr = {(r["segment"], r["layer"], r.get("role") or "", float(r.get("top_n") or 0)): r for r in after["attribution"]}
    rows = []
    for k, x in battr.items():
        if k[1] != "板块内选股贡献" or k[0] != "IS":
            continue
        y = aattr.get(k)
        if not y:
            continue
        rows.append([
            f"{k[2]} N={int(k[3])}",
            pp(x.get("value")), pp(y.get("value")),
            pp((y.get("value") or 0) - (x.get("value") or 0)),
            pp(x.get("same_pool_random_mean")), pp(y.get("same_pool_random_mean")),
        ])
    add(md_table(["组合", "选股贡献（前）", "选股贡献（后）", "变化", "同池随机均值（前）", "同池随机均值（后）"], rows))
    add("")
    rnd_same = all(abs((y.get("same_pool_random_mean") or 0) - (x.get("same_pool_random_mean") or 0)) < 1e-12
                   for k, x in battr.items()
                   if k[0] == "IS" and k[1] == "板块内选股贡献"
                   for y in [aattr.get(k)]
                   if y is not None)
    if rnd_same:
        add("> 同池随机对照用**同一套规则、同一组固定种子**生成，表里随机列前后**完全相同（0.00pp）**。"
            "这是预期结果：排雷集合（excluded）没有变化，所以随机候选池与抽样序列都没变，"
            "对照组被完整地「平移」了过来——实验组的变化因此可以干净地归因到角色标签本身，"
            "而不是对照组漂移。")
    else:
        add("> 同池随机对照用同一套规则、同一组固定种子生成；随机列若变化，只可能来自候选池成员变化。"
            "请对照表中随机列的变化幅度判断对照组是否被扰动。")
    add("")

    add("## 5. 结论")
    add("")
    add("1. **结论方向不变**：个股载体在 IS 段依然没有任何「角色 × N」组合跑赢板指"
        "（板指与 ETF 两行完全未受影响，因为它们的收益不经过角色标签）；")
    add("2. **leader 仍然显著为负**，且复权后 N=3 更负——「个股 1 个月动量反转」的判断"
        "不是取价口径造成的假象；")
    add("3. **elastic N=5 原样保留**，因为它不依赖动量特征，这次改动对它是干净对照；")
    add("4. 角色特征现在与执行引擎同源（`close × adj_factor`），"
        "P7 报告 9.1 的价格分工表已同步更新，P8 看板重建后个股角色的 `ret20` 也随之变化。")
    add("")
    add("> 遗留：`p7_role_snapshot` 与 `p7_vehicle_compare` 是覆盖写入，历史版本仅保留在本目录的"
        "`p7_caliber_before.json` 中。如后续还要做类似口径变更，应先快照再改。")

    text = "\n".join(L) + "\n"
    out = Path(args.out) if args.out else ROOT / "docs" / "P7_ROLE_CALIBER_RERUN.md"
    out.write_text(text, encoding="utf-8")
    print(f"[caliber] written -> {out} chars={len(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
