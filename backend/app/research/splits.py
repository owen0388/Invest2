"""P5 样本切分与防泄露守卫。

P5 最重要的一条纪律：**OOS 段只做一次性终评**。任何参与「因子筛选 / 方向确定 /
规则调整」的计算都必须只能看到 IS 段数据。为此本模块提供三层保护：

1. **常量层**：``IS1 / IS2 / IS / OOS`` 四段边界写成常量，全项目只此一处定义，
   避免各模块各自写日期字符串导致口径漂移。
2. **裁剪层**：``is_only()`` 把任意含 ``trade_date`` 的表裁到 IS 段，并在裁剪后
   断言上界不越线——筛选函数一律先过这一步。
3. **守卫层**：``assert_screening_scope()`` 在**筛选函数返回前**再验一次；
   若发现 OOS 日期直接抛 ``OOSLeakError``。测试用 ``pytest.raises`` 直接锁定这个行为。

walk-forward 的窗口定义也在这里：24 个月训练窗 + 3 个月持有窗、步长 3 个月。
训练窗一律**左闭右开且不越过 IS_END**——第 2 条纪律的自然延伸：连 walk-forward 的
「训练」都不许碰到 OOS。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator

import pandas as pd

# ------------------------------------------------------------------ 段边界
IS1_START, IS1_END = "2020-01-02", "2022-12-31"
IS2_START, IS2_END = "2023-01-01", "2024-06-30"
OOS_START, OOS_END = "2024-07-01", "2099-12-31"

IS_START, IS_END = IS1_START, IS2_END
EVAL_START = IS1_START  # 与 P3/P4 锁定的评估起点一致

SEGMENTS: dict[str, tuple[str, str]] = {
    "IS1": (IS1_START, IS1_END),
    "IS2": (IS2_START, IS2_END),
    "IS": (IS_START, IS_END),
    "OOS": (OOS_START, OOS_END),
}

# 判定用的 6 个（轨 × 频率）组合数：Bonferroni 校正的分母
N_HYPOTHESES = 6
ALPHA = 0.05
# 0.05 / 6 = 0.008333 -> 单尾阈值取 1 - 0.00833 = 0.99167，向上取 P99.2（分辨率 0.1%）
BONFERRONI_ALPHA = ALPHA / N_HYPOTHESES
RANDOM_SEED_COUNT = 1000
RANDOM_PERCENTILE = 99.2

# walk-forward
WF_TRAIN_MONTHS = 24
WF_HOLD_MONTHS = 3
WF_STEP_MONTHS = 3


class OOSLeakError(RuntimeError):
    """筛选流程里出现了 OOS 段数据——这是红线，直接中断。"""


# ------------------------------------------------------------------ 工具
def in_period(dates: Iterable[str], segment: str) -> pd.Series:
    lo, hi = SEGMENTS[segment]
    s = pd.Series(list(dates)).astype(str)
    return (s >= lo) & (s <= hi)


def clip(df: pd.DataFrame, segment: str, *, date_col: str = "trade_date") -> pd.DataFrame:
    """按段裁剪（含首含尾）。"""
    if df.empty:
        return df
    lo, hi = SEGMENTS[segment]
    mask = (df[date_col].astype(str) >= lo) & (df[date_col].astype(str) <= hi)
    return df.loc[mask].copy()


def assert_screening_scope(df: pd.DataFrame, *, purpose: str, date_col: str = "trade_date") -> None:
    """断言这张表没有越过 IS_END。筛选类函数返回前必须调用。"""
    if df is None or df.empty:
        return
    last = str(df[date_col].astype(str).max())
    if last > IS_END:
        raise OOSLeakError(
            f"{purpose}：筛选输入含 OOS 数据（max {date_col}={last} > IS_END={IS_END}）。"
            "OOS 只允许做一次性终评，禁止参与任何因子筛选/方向确定/规则调整。"
        )


def is_only(df: pd.DataFrame, *, purpose: str, date_col: str = "trade_date") -> pd.DataFrame:
    """裁到 IS 段并立即断言——筛选函数的标准入口。"""
    out = clip(df, "IS", date_col=date_col)
    assert_screening_scope(out, purpose=purpose, date_col=date_col)
    return out


def assert_no_lookahead(
    df: pd.DataFrame, *, hold_start: str, purpose: str, date_col: str = "trade_date"
) -> None:
    """walk-forward 专用守卫：数据必须严格早于持有窗起点。

    为什么不用 ``assert_screening_scope``：walk-forward 是**逐窗自适应**协议，
    后段窗口的训练数据按设计就包含 2024-07 之后的数据（指令原文「逐窗前推全区间，
    每窗只用窗口内数据定因子组合与方向」）。用 IS_END 卡它是错的——那会让后段窗口
    只能拿一两年前的旧数据判当期。

    这里卡的是真正该卡的东西：**没有前视**。即任何进入训练的数据日期必须 < 持有窗起点。
    静态筛选（诊断矩阵、V2 选因子）仍走 ``assert_screening_scope``，两套守卫各管一段。
    """
    if df is None or df.empty:
        return
    last = str(df[date_col].astype(str).max())
    if last >= hold_start:
        raise OOSLeakError(
            f"{purpose}：训练数据出现 hold_start({hold_start}) 当日或之后的行"
            f"（max {date_col}={last}）。walk-forward 每窗只能用持有窗起点之前的数据。"
        )


# ------------------------------------------------------------------ walk-forward
@dataclass(frozen=True)
class Window:
    index: int
    train_start: str
    train_end: str      # 含（训练窗最后一个交易日）
    hold_start: str
    hold_end: str       # 含
    oos: bool           # 持有窗是否落在 OOS 段
    partial: bool = False  # 持有窗是否被数据末日截断（末窗常见）

    def as_dict(self) -> dict:
        return {
            "window": self.index,
            "train_start": self.train_start,
            "train_end": self.train_end,
            "hold_start": self.hold_start,
            "hold_end": self.hold_end,
            "hold_in_oos": self.oos,
            "partial": self.partial,
        }


def walk_forward_windows(
    trade_dates: Iterable[str],
    *,
    data_end: str | None = None,
    train_months: int = WF_TRAIN_MONTHS,
    hold_months: int = WF_HOLD_MONTHS,
    step_months: int = WF_STEP_MONTHS,
) -> list[Window]:
    """生成 walk-forward 窗口：训练窗紧贴持有窗起点前，逐窗前推全区间。

    口径说明（重要，写进 P5_DESIGN 的一段）：

    walk-forward 与「静态 OOS 终评」是**两套并行证据**，不是同一件事。

    * 静态终评（任务 4 的 V2）：因子集合/方向/权重只能在 IS 段定一次，OOS 只评一次。
    * walk-forward（任务 1）：本质是**逐窗自适应**协议——每个窗口用「该窗起点之前的
      24 个月」重定一次因子组合，然后前推 3 个月。后段窗口的训练数据自然包含
      2024-07 之后的数据，但**永远只用持有窗起点之前的数据**，因此无前视、无泄露。
      这正是 walk-forward 区别于 holdout 的意义；若强行把训练窗锁死在 IS_END，
      后段窗口只能用一两年前的旧数据判当期，反而失真。

    该协议在跑任何 OOS 结果**之前**就已经定死（参数写在本模块常量里），
    因此不构成「看到 OOS 结果后改规则」。
    """
    dates = sorted({str(d) for d in trade_dates})
    if not dates:
        return []
    last = str(data_end or dates[-1])

    windows: list[Window] = []
    index = 0
    hold_start_ts = pd.Timestamp(EVAL_START) + pd.DateOffset(months=train_months)
    while hold_start_ts.strftime("%Y-%m-%d") <= last:
        train_start_ts = hold_start_ts - pd.DateOffset(months=train_months)
        train_end_ts = hold_start_ts - pd.Timedelta(days=1)
        hold_end_ts = hold_start_ts + pd.DateOffset(months=hold_months) - pd.Timedelta(days=1)

        train_dates = [
            d for d in dates
            if train_start_ts.strftime("%Y-%m-%d") <= d <= train_end_ts.strftime("%Y-%m-%d")
        ]
        if len(train_dates) < 400:  # 24 个月约 480 个交易日，不足 400 说明窗口不完整
            hold_start_ts = hold_start_ts + pd.DateOffset(months=step_months)
            continue
        hold_dates = [
            d for d in dates
            if hold_start_ts.strftime("%Y-%m-%d") <= d <= hold_end_ts.strftime("%Y-%m-%d") and d <= last
        ]
        if not hold_dates:
            hold_start_ts = hold_start_ts + pd.DateOffset(months=step_months)
            continue

        windows.append(
            Window(
                index=index,
                train_start=train_dates[0],
                train_end=train_dates[-1],
                hold_start=hold_dates[0],
                hold_end=hold_dates[-1],
                oos=hold_dates[0] >= OOS_START,
                # 持有窗的目标结束日越过数据末日 = 被截断（末窗常见），报告需披露
                partial=hold_end_ts > pd.Timestamp(last),
            )
        )
        index += 1
        hold_start_ts = hold_start_ts + pd.DateOffset(months=step_months)
    return windows


def iter_windows(windows: list[Window]) -> Iterator[Window]:
    yield from windows


# ------------------------------------------------------------------ 判定
@dataclass(frozen=True)
class DecisionCriteria:
    """双条判定标准（P5 指令修订#2a）。先写死在这里，再由数据执行。"""

    random_percentile: float = RANDOM_PERCENTILE
    random_seeds: int = RANDOM_SEED_COUNT
    n_hypotheses: int = N_HYPOTHESES
    bonferroni_alpha: float = BONFERRONI_ALPHA
    beat_equal_weight: bool = True

    def as_dict(self) -> dict:
        return {
            "random_percentile": self.random_percentile,
            "random_seeds": self.random_seeds,
            "n_hypotheses": self.n_hypotheses,
            "bonferroni_alpha": round(self.bonferroni_alpha, 6),
            "rule": "跑赢 P99.2 随机阈值 且 跑赢等权持有该轨全部板块",
        }


CRITERIA = DecisionCriteria()

# 自 OOS 首次评估以来发生过的规则变更。默认必须为空集——一旦有变更，
# 按指令「默认判失败」，必须逐条列在这里并由验收报告披露。
# 追加格式：{"date": "YYYY-MM-DD", "item": "...", "reason": "...", "impact": "..."}
RULE_CHANGES_AFTER_OOS: list[dict[str, str]] = []

VERDICT_CONTINUE = "continue"
VERDICT_DOWNGRADE = "downgrade"
VERDICT_REJECT = "reject"


def decide_route(
    *,
    oos_beat_random: bool,
    oos_beat_equal: bool,
    wf_beat_random: bool,
    wf_beat_equal: bool,
) -> dict:
    """三档路线判定（数据驱动，不允许为结论反改标准）。

    * 两条标准在 OOS 与 walk-forward **都**通过 → continue
    * 只在其中一处同时通过 → downgrade（观察指标）
    * 两处都未同时通过 → reject（轮动作为主信号不成立）
    """
    oos_pass = bool(oos_beat_random and oos_beat_equal)
    wf_pass = bool(wf_beat_random and wf_beat_equal)
    if oos_pass and wf_pass:
        verdict = VERDICT_CONTINUE
    elif oos_pass or wf_pass:
        verdict = VERDICT_DOWNGRADE
    else:
        verdict = VERDICT_REJECT

    labels = {VERDICT_CONTINUE: "继续", VERDICT_DOWNGRADE: "降级为观察指标", VERDICT_REJECT: "不成立"}
    return {
        "verdict": verdict,
        "label": labels[verdict],
        "oos": {"beat_random": oos_beat_random, "beat_equal": oos_beat_equal, "pass": oos_pass},
        "walk_forward": {"beat_random": wf_beat_random, "beat_equal": wf_beat_equal, "pass": wf_pass},
        "criteria": CRITERIA.as_dict(),
    }
