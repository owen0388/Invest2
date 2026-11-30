# Invest 2.0 — P3 板块信号有效性统计层验收报告

> 生成时间：2026-11-25T09:33:08Z　|　生成脚本：`scripts/build_p3_report.py`　|　数据锚点（最近已发布交易日）：`2026-11-24`
>
> 本报告所有数字由脚本从 `data/research/`、`data/findings/`、`meta.db` 现算，不含手工填写。

## 验收结论：**PASS**

全部自动校验项通过：双表末日对齐、51 板块全量覆盖、首日指标完整、分位预热在 2020 年上半年生效、尾部截断无局部收益顶替、as-of 独立重算一致、Layer 4 重跑指纹一致。

**这是什么**：P3 产出的是「信号条件 → 未来超额收益分布」的历史统计事实表。它不是交易策略、不是推荐系统、不是评分模型；表里没有任何推荐/评分/排名语义字段。

## 1. 中证细分指数扩展：选了什么、和既有板块什么关系

**筛选口径**：① `index_weight` 必须有 2019-06 起的逐期权重（否则无法做当期成分广度）；② 每期成分数 ≥ 13（太窄的行业广度没有统计意义）；③ 彼此行业不重叠；④ 不与已有 10 个中证一级同名——`300能源`/`300材料`/`800医药` 这类是同口径变体，与原一级板块高度重复，**未采纳**。最终选定 10 个：

| 代码 | 名称 | 所属中证一级 | 当期成分数 | 与一级最大重叠率 | 重叠对象 |
| --- | --- | --- | --- | --- | --- |
| 930679.CSI | 500电子 | 信息 | 31 | 100% | `000935.SH` |
| 930680.CSI | 500计算机 | 信息 | 15 | 100% | `000935.SH` |
| 930681.CSI | 500医药 | 医药 | 36 | 100% | `000933.SH` |
| 930682.CSI | 500食品饮料 | 消费 | 10 | 100% | `000932.SH` |
| 930683.CSI | 500电力设备 | 工业 | 39 | 100% | `000988.CSI` |
| 930684.CSI | 500机械 | 工业 | 32 | 100% | `000988.CSI` |
| 930694.CSI | 500有色 | 材料 | 18 | 100% | `000987.SH` |
| 930675.CSI | 500传媒 | 信息 | 14 | 93% | `000994.CSI` |
| 930677.CSI | 500汽车汽配 | 可选 | 21 | 100% | `000989.SH` |
| 000820.CSI | 煤炭指数 | 能源 | 25 | 48% | `000928.SH` |

**新增内部两两重叠**：实测交集全为 0（10 个行业互不重叠）。

**与既有板块的关系是「包含」而不是「重复」**：上表重叠率是「新板块成分落在某个中证一级里的比例」，中位数接近 100% 说明它们是该一级行业的**子集**（例如 `500电子` 的 31 只全部属于 `信息` 一级的数百只），粒度更细、覆盖更窄，因此信号含义与一级不同——但**不能把两者当成独立板块合并统计**，报告所有统计都按 `board_id` 分行，不做跨层级加总。

| 表 | 板块数 | 层级分布 | 行数 | 区间 | 首日指标完整率 | 体积 |
| --- | --- | --- | --- | --- | --- | --- |
| `board_trend` | 51 | {'L1': 41, 'L2': 10} | 85,170 | 2020-01-02 ~ 2026-11-24 | 100.0% | 12.4 MB |
| `board_breadth` | 51 | {'csi_exact': 20, 'sw_upper_bound': 31} | 84,971 | 2020-01-02 ~ 2026-11-24 | — | 2.3 MB |

**两表覆盖一致性**：趋势末日 `2026-11-24`、广度末日 `2026-11-24`，已对齐；仅趋势有的板块 无，仅广度有的板块 无。

> **P2 交接问题已修**：P2 结束时趋势末日 2026-11-25、广度末日 2026-11-24。根因是趋势取官方指数日线（指数端有时比个股端早一天更新），广度取个股后复权价（受个股行情发布约束）。P3 起统一锚定「个股行情最近已发布交易日」（`backend/app/research/common.py::latest_published_date`），两表都按同一锚点收敛，并在重算后调用 `prune_after` 清掉上限之外的旧行。

## 2. 分位窗口预热验证（min_periods=60 是否真的生效）

分位实现：`rolling(250, min_periods=60).rank(pct=True)`——前 250 个交易日呈扩张窗口（用当时已有的全部历史），满 250 日后自动切换为固定 250 日滚动窗口，全程不使用未来数据。

| 探针日期 | 当日板块行数 | 分位已填充 | 填充率 |
| --- | --- | --- | --- |
| 2020-04-01 | 51 | 0 | 0.0% |
| 2020-06-30 | 51 | 51 | 100.0% |
| 2020-12-31 | 51 | 51 | 100.0% |
| 2021-01-04 | 51 | 51 | 100.0% |

首个有效分位日：`2020-04-02`——正好是 Layer 3 起点 2020-01-02 之后的第 60 个交易日，与 `min_periods=60` 的预期完全吻合。

- `2020-04-01`：填充率 0.0%。该日距起点只有 59 个交易日，**差一天**不足 60 个观测，按规则必须为空——这不是缺陷，是 as-of 纪律的代价。
- `2020-06-30`：填充率 100.0%，上半年整体填充率 **48.9%**、2020 全年 **75.4%**。

关键是「2020 年不是空的一年」：若把 `min_periods` 写成 250，2020 年全年的填充率会接近 0，子区间统计会被压缩成 2021 年以后。上面的 2020 全年填充率就是这条规则生效的直接证据。

## 3. 双口径差值监控

口径（已按修订版钉死）：`diff = mean(up_ratio | csi_exact 全部板块) − mean(up_ratio | sw_upper_bound 全部板块)`，不做板块级一一映射。|diff| > 5.0pp 且连续 5 个交易日即告警。

| 指标 | 值 |
| --- | --- |
| 序列产出 | `1670` 个交易日（`data/research/caliber_diff/`） |
| 区间 | 2020-01-02 ~ 2026-11-24 |
| 历史最大绝对差 | **49.255pp**（2024-02-07） |
| 平均绝对差 | 6.054pp |
| 超过 5pp 的天数 | 773 天（占 46.3%） |
| 连续 5 日以上告警 | 79 天 / 28 个告警窗口 |

**告警窗口（前 6 个）：**

| 起点 | 终点 | 峰值绝对差 |
| --- | --- | --- |
| 2021-01-19 | 2021-01-25 | 12.53pp |
| 2021-12-08 | 2021-12-15 | 9.51pp |
| 2021-12-22 | 2021-12-29 | 15.28pp |
| 2022-02-28 | 2022-03-07 | 12.02pp |
| 2022-08-26 | 2022-09-06 | 11.17pp |
| 2023-03-23 | 2023-04-10 | 16.01pp |

> 这个结果本身就是一个结论：平均绝对差 6.054pp、最大 49.255pp，说明 `sw_upper_bound` 与 `csi_exact` 的「市场温度」在极端行情里会显著分离（2024-02 小微盘流动性危机期间最明显）。因此两套口径在整个 P3 统计里严格分行，任何跨口径合并都会引入不可忽略的偏差。

## 4. 信号统计表（events 口径）

共 14 个信号 × 51 个板块 × 2 基准 × 4 窗口 × 3 区间 × 5 种样本口径，落盘 `data/findings/signal_stats/` 共 **52,752** 行（其中 pooled 行 1,344）。

**触发事件最少的组合**：`trend_ret60_high` × `csi_exact` × `csi:000989.SH`，20 日 / 沪深300 基准下只有 **10** 个 events（**样本不足（< 30），不可作为独立结论**）。全表共 **192** 个（板块×信号×窗口×基准）组合 events < 30，已逐行打 `insufficient_sample`。

**连续触发最严重**：按信号汇总 `active_days / events` 最大的是 `trend_ret60_high`（9.46 倍）；单板块层面极值是 `trend_ret60_high` × `csi:000989.SH`，10 个事件对应 249 个触发日，比值 **24.90**。这类信号的状态会长期驻留（例如 60 日动量高档一旦成立会连续几十天成立），若不做 events 去重，样本量会被虚增数倍、胜率的置信区间会被严重高估。

**信号 vs 无信号日对照（胜率差，取 20 日 / 沪深300）：**

| 信号 | events 合计 | active_days 合计 | active/events |
| --- | --- | --- | --- |
| trend_ret60_high | 13668 | 129242 | 9.46 |
| trend_ret60_low | 17658 | 152928 | 8.66 |
| breadth_a60_high | 16366 | 121380 | 7.42 |
| breadth_a60_low | 20844 | 145788 | 6.99 |
| trend_ret20_high | 23212 | 127084 | 5.47 |
| trend_ret20_low | 25596 | 137330 | 5.37 |
| trend_ma_bear | 31518 | 119884 | 3.80 |
| trend_ma_bull | 32016 | 120014 | 3.75 |
| combo_bear_low | 20812 | 72132 | 3.47 |
| combo_bull_high | 18036 | 59510 | 3.30 |
| breadth_nh20_low | 56994 | 137504 | 2.41 |
| breadth_nh20_high | 57034 | 131978 | 2.31 |
| breadth_up_low | 102490 | 128572 | 1.25 |
| breadth_up_high | 102118 | 127672 | 1.25 |

与「无信号日」对照后，胜率提升最大的组合是 `trend_ret60_high` × `csi_exact` × 000300 基准 × 10 日窗口（+6.22pp），最差的是 -7.16pp。整体看信号的方向性优势很弱——这本身是 P3 应有的诚实结果：**先证明「多数板块信号没有稳定超额」，再谈组合**。

**pooled 分布（全板块合并，20 日 / 沪深300；仅作参考，不得冒充单板块结论）：**

| 信号 | 口径 | 样本数 | 均值 | 中位数 | P10 | P90 | 胜率 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| breadth_a60_high | csi_exact | 837 | 0.52% | -0.18% | -6.09% | 7.77% | 48.7% |
| breadth_a60_low | csi_exact | 1062 | 0.37% | -0.21% | -6.57% | 8.15% | 48.7% |
| breadth_nh20_high | csi_exact | 2848 | 0.54% | -0.04% | -6.42% | 8.06% | 49.7% |
| breadth_nh20_low | csi_exact | 2728 | 0.41% | -0.03% | -6.20% | 7.56% | 49.9% |
| breadth_up_high | csi_exact | 5048 | 0.54% | -0.11% | -6.33% | 8.27% | 49.2% |
| breadth_up_low | csi_exact | 4971 | 0.34% | -0.16% | -6.57% | 7.98% | 48.7% |
| combo_bear_low | csi_exact | 1082 | 0.12% | -0.31% | -6.60% | 7.82% | 46.9% |
| combo_bull_high | csi_exact | 962 | 0.65% | -0.13% | -6.29% | 8.73% | 48.8% |
| trend_ma_bear | csi_exact | 1608 | 0.17% | -0.31% | -6.23% | 7.33% | 47.1% |
| trend_ma_bull | csi_exact | 1590 | 0.55% | -0.11% | -6.62% | 8.69% | 48.9% |
| trend_ret20_high | csi_exact | 1137 | 0.47% | -0.37% | -6.59% | 8.41% | 46.9% |
| trend_ret20_low | csi_exact | 1314 | 0.28% | -0.33% | -6.48% | 8.01% | 47.3% |
| trend_ret60_high | csi_exact | 660 | 1.34% | 0.66% | -5.83% | 9.77% | 54.5% |
| trend_ret60_low | csi_exact | 846 | 0.30% | -0.34% | -6.29% | 7.40% | 46.1% |
| breadth_a60_high | sw_upper_bound | 1220 | 0.62% | 0.22% | -6.32% | 8.54% | 51.9% |
| breadth_a60_low | sw_upper_bound | 1546 | 0.15% | 0.14% | -6.74% | 7.05% | 51.6% |
| breadth_nh20_high | sw_upper_bound | 4295 | 0.50% | 0.15% | -6.50% | 7.61% | 51.3% |
| breadth_nh20_low | sw_upper_bound | 4420 | -0.01% | -0.21% | -6.97% | 7.22% | 47.9% |
| breadth_up_high | sw_upper_bound | 7729 | 0.51% | 0.20% | -6.38% | 7.72% | 51.4% |
| breadth_up_low | sw_upper_bound | 7875 | 0.02% | -0.27% | -6.97% | 7.30% | 47.8% |
| combo_bear_low | sw_upper_bound | 1521 | -0.14% | 0.18% | -7.62% | 6.73% | 51.2% |
| combo_bull_high | sw_upper_bound | 1301 | 0.70% | 0.40% | -6.39% | 8.55% | 53.1% |
| trend_ma_bear | sw_upper_bound | 2345 | -0.06% | -0.05% | -6.96% | 6.50% | 49.6% |
| trend_ma_bull | sw_upper_bound | 2422 | 0.50% | 0.05% | -6.58% | 8.42% | 50.4% |
| trend_ret20_high | sw_upper_bound | 1766 | 0.49% | 0.15% | -6.56% | 8.02% | 51.1% |
| trend_ret20_low | sw_upper_bound | 1901 | 0.04% | -0.26% | -6.82% | 7.15% | 47.8% |
| trend_ret60_high | sw_upper_bound | 1058 | 0.22% | -0.19% | -6.37% | 7.81% | 48.1% |
| trend_ret60_low | sw_upper_bound | 1365 | -0.11% | -0.40% | -7.21% | 6.91% | 46.2% |

## 5. 尾部截断验证

校验规则：每个板块的 `fwd_ret_h` 非空行数必须严格等于 `总行数 − h`。共检查 204 组（板块 × 4 个窗口），失败 **0** 组。

最近 60 个交易日（截至 `2026-11-24`）内，`trend_ret20_high` 共产生 72 个触发事件，其中 20 日超额收益为 NaN 的有 **25** 个——全部是窗口尚未走完的尾部事件，被剔除而不是用局部收益顶替。

> 等价说法：任何一个非空的 60 日超额收益，其背后都真的有 60 个交易日，没有一个是用 12 天数据冒充的。

## 6. as-of 纪律专项抽检

随机抽 `csi:000820.CSI` × `2022-01-24`：绕开信号层，直接从 `board_trend` 取该日及之前的 `ret20`，取最近 250 个观测用 `rank(pct=True)` 独立重算分位。

| 项 | 值 |
| --- | --- |
| 落盘分位（`q_ret20`） | 0.52 |
| 独立重算（仅用历史） | 0.52 |
| 差异 | 0.0 |
| 若误用全序列排名（含未来） | 0.610778（确实不同） |

差异为 0 说明落盘值与「只用手头信息」的重算完全一致；对照组说明如果误把整段历史一次性排名，结果会偏（这正是最常见的未来函数写法）。

## 7. 子区间稳定性

按 2020-2022 / 2023-2026 两段分别重算 events 胜率，差值绝对值 > 10pp 记为不稳定。共 5,712 个（信号×板块×基准×窗口）组合，其中两段样本都 ≥ 30 的可用组合 **2,352** 个，不稳定 **1,020** 个（43.4%）。

**胜率差最大的组合（按 events 口径）：**

| 信号 | 口径 | 板块 | 基准 | 窗口 | 2020-2022 胜率 | 2023-2026 胜率 | 差值 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| trend_ma_bear | csi_exact | csi:930679.CSI | 000985 | 10 | 15.6% | 75.0% | -59.4pp |
| trend_ma_bear | csi_exact | csi:930679.CSI | 000300 | 10 | 21.9% | 75.0% | -53.1pp |
| trend_ma_bull | sw_upper_bound | sw:801210.SI | 000985 | 60 | 52.8% | 0.0% | +52.8pp |
| breadth_up_high | sw_upper_bound | sw:801120.SI | 000300 | 60 | 75.0% | 24.8% | +50.2pp |
| trend_ma_bull | csi_exact | csi:930682.CSI | 000985 | 60 | 61.9% | 13.3% | +48.6pp |
| trend_ret20_low | sw_upper_bound | sw:801730.SI | 000985 | 20 | 71.9% | 23.3% | +48.5pp |

**按信号统计不稳定组合数：**

| 信号 | 不稳定组合数 |
| --- | --- |
| breadth_nh20_low | 191 |
| trend_ma_bull | 172 |
| breadth_nh20_high | 166 |
| breadth_up_low | 138 |
| breadth_up_high | 137 |
| trend_ma_bear | 127 |
| trend_ret20_low | 59 |
| trend_ret20_high | 17 |
| combo_bear_low | 6 |
| breadth_a60_high | 4 |
| trend_ret60_high | 3 |

> 稳定性差不是「信号无效」的证明，而是「不能跨区间直接套用」的证据。P4 若要做因子组合，必须把区间稳定性当作准入门槛之一。

## 8. 信号相关性（避免把同源信号当独立因子）

同一口径下 14 个 0/1 信号序列的两两 Pearson 相关（等价 phi 系数），共 182 对，最大非对角相关 **0.7517**。

| 口径 | 信号 A | 信号 B | 相关 |
| --- | --- | --- | --- |
| csi_exact | trend_ma_bear | combo_bear_low | 0.7517 |
| sw_upper_bound | trend_ma_bear | combo_bear_low | 0.7422 |
| csi_exact | trend_ma_bull | combo_bull_high | 0.6867 |
| csi_exact | breadth_a60_low | combo_bear_low | 0.6823 |
| csi_exact | breadth_a60_high | combo_bull_high | 0.6734 |
| sw_upper_bound | trend_ma_bull | combo_bull_high | 0.6570 |
| sw_upper_bound | breadth_a60_high | combo_bull_high | 0.6552 |
| sw_upper_bound | breadth_a60_low | combo_bear_low | 0.6506 |

**专项：新高类广度信号 vs 动量信号**（P3 指令要求单独看清，避免 P4 把它们当两个独立因子）

| 口径 | 信号 A | 信号 B | 相关系数 |
| --- | --- | --- | --- |
| csi_exact | trend_ret20_high | breadth_nh20_high | +0.3569 |
| csi_exact | trend_ret20_high | breadth_nh20_low | -0.1601 |
| csi_exact | trend_ret20_low | breadth_nh20_high | -0.2244 |
| csi_exact | trend_ret60_high | breadth_nh20_high | +0.1626 |
| csi_exact | trend_ret60_high | breadth_nh20_low | -0.0917 |
| csi_exact | trend_ret60_low | breadth_nh20_high | -0.1595 |
| sw_upper_bound | trend_ret20_high | breadth_nh20_high | +0.3515 |
| sw_upper_bound | trend_ret20_high | breadth_nh20_low | -0.1737 |
| sw_upper_bound | trend_ret20_low | breadth_nh20_high | -0.2275 |
| sw_upper_bound | trend_ret60_high | breadth_nh20_high | +0.1583 |
| sw_upper_bound | trend_ret60_high | breadth_nh20_low | -0.1104 |
| sw_upper_bound | trend_ret60_low | breadth_nh20_high | -0.1361 |

同向配对的相关系数落在 **-0.228 ~ +0.357**（反向配对为负），说明二者**有共同成分但远不重合**：新高占比是横截面统计（多少只成分股在创 20 日新高），动量是板块自身涨跌幅（涨了多少），前者含「参与广度」信息，后者只有「幅度」。P4 若同时入模，需要做正交化或至少做共线性诊断，不能默认它们独立。

另外，`combo_*` 与它的两个组成信号天然高相关（组合 = 趋势 AND 广度），这属于定义使然，不代表新信息——P4 不应把 combo 与成分信号同时入模。

## 9. 剩余缺口与 P4 前准备

| 级别 | 缺口 | 影响 | 建议 |
| --- | --- | --- | --- |
| high | 双口径差值告警 79 天（最大 49.255pp） | 申万能上界在极端行情里系统性偏离中证口径，跨口径结论不可直接合并 | P4 前把 sw_upper_bound 只用于同口径纵向对比，跨口径改用 csi_exact |
| medium | 192 个（板块 × 信号 × 窗口 × 基准）组合 events < 30 | 这些组合的胜率不可当作独立结论，只能参考 pooled 口径 | P4 用更长区间或更宽板块池提升样本，不得降低阈值凑数 |
| medium | 申万 out_date 仍为空，成员只能 in_date 单端近似 | sw_upper_bound 结构性偏多，广度偏乐观 | 继续每日快照累积，3~6 个月后用快照差分替代 |
| low | 分位档位自 2020-04-02 起才有效（此前 60 个交易日不足） | 2020 年 1~3 月对分位类信号是空窗（趋势类信号不受影响） | P4 若需覆盖 2020Q1，可把 Layer 3 起点前移到 2019-06-03 做分位预热 |
| low | news_board_signal 只有采集当日，无法回补历史 | P4 的事件研究缺少历史新闻面 | 从 P3 起逐日累积，正文抽取顺延 P4 |

## 10. 例行化与可复现性

| findings 表 | 行数 | 内容指纹 | 刷新方式 |
| --- | --- | --- | --- |
| signal_stats | 52,752 | `8859e950b6e8cc3c5b5cdc2d6cd6eef4` | `scripts/refresh_findings.py` |
| signal_stability | 5,712 | `3ec1267f100c1760b416682cebb5d441` | `scripts/refresh_findings.py` |
| signal_correlation | 210 | `1bf4f3118d02017552ffd261ddc652f7` | `scripts/refresh_findings.py` |

指纹剔除 `fetched_at` 等血缘字段后按行排序取 sha256。`scripts/refresh_findings.py --check-idempotent` 连跑两次，两次指纹一致即证明 findings 是「可重建的例行产物」而不是一次性手算结果。

**调度**：`scripts/register_daily_task.ps1` 注册两个 Windows 计划任务——

- `Invest2-DailySync`：周一至周五 15:30 跑 `scripts/schedule_daily.py`（Layer 2 增量 → 门禁 → 快照 → Layer 3 → 双口径监控）
- `Invest2-WeeklyFindings`：每周六 09:00 跑 `scripts/refresh_findings.py`（Layer 4）

失败语义：脚本退出码非 0 即失败，计划任务的 `LastTaskResult` 会显示非 0；同时 `ingestion_runs` 与 `data/raw/schedule_runs/*.json` 留痕，可用 `python scripts/schedule_daily.py --status` 复核。

## 附录：信号定义

| signal_id | 名称 | 类型 | 触发条件 |
| --- | --- | --- | --- |
| trend_ma_bull | 均线多头排列 | trend | close > ma5 > ma20 > ma60 |
| trend_ma_bear | 均线空头排列 | trend | close < ma5 < ma20 < ma60 |
| trend_ret20_high | 20日涨幅高档 | trend | ret20 处于自身 250 日分位 >= 80% |
| trend_ret20_low | 20日涨幅低档 | trend | ret20 处于自身 250 日分位 <= 20% |
| trend_ret60_high | 60日涨幅高档 | trend | ret60 处于自身 250 日分位 >= 80% |
| trend_ret60_low | 60日涨幅低档 | trend | ret60 处于自身 250 日分位 <= 20% |
| breadth_up_high | 上涨家数占比高档 | breadth | up_ratio 250 日分位 >= 80% |
| breadth_up_low | 上涨家数占比低档 | breadth | up_ratio 250 日分位 <= 20% |
| breadth_nh20_high | 20日新高占比高档 | breadth | new_high_20_ratio 250 日分位 >= 80% |
| breadth_nh20_low | 20日新高占比低档 | breadth | new_high_20_ratio 250 日分位 <= 20% |
| breadth_a60_high | 站上60日均线占比高档 | breadth | above_ma60_ratio 250 日分位 >= 80% |
| breadth_a60_low | 站上60日均线占比低档 | breadth | above_ma60_ratio 250 日分位 <= 20% |
| combo_bull_high | 趋势多头+广度高档 | combo | ma_align=bull 且 above_ma60_ratio 高档 |
| combo_bear_low | 趋势空头+广度低档 | combo | ma_align=bear 且 above_ma60_ratio 低档 |

分档规则：过去 250 日分位（`min_periods=60`）≥ 80% 为高档、≤ 20% 为低档，中间区间不触发。

*报告由 `scripts/build_p3_report.py` 于 2026-11-25T09:33:08Z 自动生成。*
