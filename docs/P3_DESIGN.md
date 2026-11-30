# Invest 2.0 — P3 板块信号有效性统计层设计说明

> 版本：P3　|　编写日期：2026-11-25　|　上游：P2 板块研究层（41 板块 → P3 扩至 51 板块）
>
> **阶段边界**：P3 只产出「信号条件 → 未来超额收益分布」的历史统计事实表（Layer 4）。
> 不做交易策略、不做推荐系统、不做评分模型、不做事件研究（顺延 P4）、不做前端。

---

## 0. P2 交接事项的处理结果

### 0.1 两表末日不一致（趋势 2026-11-25 / 广度 2026-11-24）

**现象**：P2 结束时 `board_trend` 末日 2026-11-25，`board_breadth` 末日 2026-11-24。

**根因**：两表的取价来源不同，发布节奏也不同。

| 表 | 价格来源 | 约束 |
| :--- | :--- | :--- |
| `board_trend` | 官方指数日线（`index_daily` / `sw_daily`） | 指数端有时比个股端早一天更新 |
| `board_breadth` | 个股 `stock_daily_bwd` | 必须等个股行情发布 |

**结论**：两表虽然挂在同一条 `refresh_all()` 链路，但**各自以「自身数据源的最后一天」为上限**，
不是同一条「最近已发布交易日」。这是刷新时点差异，不是数据错误。

**修复**（`backend/app/research/common.py`）：

```python
ANCHOR_DATASET = "stock_daily"          # 个股行情是硬约束
def latest_published_date() -> str: ...  # 全部研究层时间序列的统一上限
def clamp_end(end): return min(end, latest_published_date())
```

* `compute_board_trend` / `compute_breadth` 入口都先 `clamp_end`，禁止指数端多算一天；
* 重算后调用 `lake.prune_after()`，清掉旧分区里越过上限的行——否则上限从 A 收敛到 B 后，
  旧分区里 A 那天及之后的行不会被覆盖，会永久残留（P2 的 11-25 脏行就是这么来的）；
* 修复后两表末日一致（当前 2026-11-24），报告第 1 节有自动断言（`aligned`）。

### 0.2 双口径差异监控口径（修订版已钉死）

```
diff(t) = mean(up_ratio | caliber=csi_exact, 当日全部板块)
        - mean(up_ratio | caliber=sw_upper_bound, 当日全部板块)
```

* **不做板块级一一映射**：申万 31 个行业与中证 10 个行业本来不是一一对应，硬配会引入配对误差；
* 告警条件：`|diff| > 5pp` 且连续 5 个交易日；
* 语义：申万上界偏差在恶化（`sw_upper_bound` 用 `in_date` 单端过滤，成员结构上偏多）。

实现：`backend/app/research/monitor.py`，落盘 `data/research/caliber_diff/`，已并入 `refresh_all()`。

### 0.3 调度接入系统计划任务

`scripts/register_daily_task.ps1` 注册两个 Windows 计划任务：

| 任务 | 触发 | 命令 |
| :--- | :--- | :--- |
| `Invest2-DailySync` | 周一至周五 15:30 | `python scripts/schedule_daily.py` |
| `Invest2-WeeklyFindings` | 每周六 09:00 | `python scripts/refresh_findings.py` |

失败语义：脚本退出码非 0（`schedule_daily` 在任一数据集状态非 ok 时返回 1），计划任务的
`LastTaskResult` 会显示非 0；同时 `ingestion_runs` 与 `data/raw/schedule_runs/*.json` 留痕。
等效 cron：

```cron
30 15 * * 1-5  cd /d/Invest2 && /f/Python312/python.exe scripts/schedule_daily.py
0  9 * * 6     cd /d/Invest2 && /f/Python312/python.exe scripts/refresh_findings.py
```

### 0.4 Layer 3 刷新幂等校验

`backend/app/research/idempotent.py`：

* `window_fingerprint(dataset, start, end)`：取窗口内数据，剔除 `fetched_at` 等血缘列，
  按行排序后算 sha256；
* `refresh_layer3.py --check-idempotent`：刷新前后各取一次指纹并比对，不一致时退出码 1；
* 单测 `tests/test_caliber_monitor.py::TestLayer3Idempotent` 覆盖：指纹稳定、血缘列不影响指纹、
  数值改动可被检出、真跑两次 `compute_board_trend` 指纹一致、`prune_after` 清理越界行。

---

## 1. 中证细分行业指数筛选（任务 1）

### 1.1 筛选过程（有据可查）

第一步不是「挑 10 个代码」，而是先验证候选能否支撑**精确广度**：

1. 拉 `index_basic(market='CSI')` 全量 9,079 只，其中 `category=行业指数` 共 1,436 只；
2. 实测 `index_weight` 对候选是否有 2019-06 起的逐期权重（这是 `csi_exact` 口径的前提）；
3. 剔除每期成分数 < 13 的（`500零售` 4 只、`500一般零售` 3 只、`500纺织服装` 4 只、
   `500建筑材料` 5 只、`500地产` 7 只、`500煤炭` 8 只——广度统计在这些标的上没有意义）；
4. 剔除与已有中证一级同口径的变体：`300能源`/`300材料`/`300工业`/`300可选`/`300消费`/
   `300医药`/`300金融`/`300信息`/`300通信`/`300公用`（10 个）、`800医药`、`800材料` 等
   ——它们是「原一级 × 某规模指数」的切片，与既有板块高度重复，**原样照搬等于什么都没扩**；
5. 剩余候选中，同一行业只保留一个代码，保证 10 个新板块彼此行业不重叠。

### 1.2 最终选定（10 个，`CSI_SUB_INDUSTRY`）

| 代码 | 名称 | 所属中证一级 | 当期成分数 | 与一级最大重叠 | index_weight 起点 |
| :--- | :--- | :--- | ---: | ---: | :--- |
| `930679.CSI` | 500电子 | 信息 | 31 | 100%（信息） | 2019-06-28 |
| `930680.CSI` | 500计算机 | 信息 | 15 | 100%（信息） | 2019-06-28 |
| `930681.CSI` | 500医药 | 医药 | 36 | 100%（医药） | 2019-06-28 |
| `930682.CSI` | 500食品饮料 | 消费 | 10 | 100%（消费） | 2019-06-28 |
| `930683.CSI` | 500电力设备 | 工业 | 39 | 100%（工业） | 2019-06-28 |
| `930684.CSI` | 500机械 | 工业 | 32 | 100%（工业） | 2019-06-28 |
| `930694.CSI` | 500有色 | 材料 | 18 | 100%（材料） | 2019-06-28 |
| `930675.CSI` | 500传媒 | 信息 | 14 | 93%（通信） | 2019-06-28 |
| `930677.CSI` | 500汽车汽配 | 可选 | 21 | 100%（可选） | 2019-06-28 |
| `000820.CSI` | 煤炭指数 | 能源 | 25 | 48%（能源） | 2019-06-28 |

**为什么不是严格意义的「二级行业」**：中证官方指数里，真正覆盖全市场的二级行业指数代码极少
（`0008xx` 家族只有食品饮料/医药生物/煤炭/800医药 4 只，且 `000808 医药生物` 的权重数据
2020-12 才开始），能同时满足「有 2019-06 起逐期权重 + 成分数够 + 不与一级重复」的只有
「中证500 二级行业」这一族。因此本阶段的口径是：**中证500 细分行业（`500xxx` 系列）+ 1 只
全市场细分（煤炭）**，粒度细于一级，但覆盖面限于中证500 成分。

**这是一个必须写清的局限**：`500电子` 只含中证500 里的电子股（31 只），
不是全市场电子行业；它的广度反映的是「中盘电子股的温度」。P4 若要全市场细分，
需要另找数据源（如申万二级 `sw_daily` + 每日快照）。

### 1.3 与既有 41 板块的重叠关系

* **新增内部**：10 个板块两两交集实测全为 0（互不重叠）；
* **新增 vs 中证一级**：9 个是 100% 包含关系（子集），`煤炭指数` 48% 落在 `中证能源` 内
  （煤炭指数含焦炭/煤化工等，与能源一级口径不完全嵌套）；
* **新增 vs 申万一级**：无同名行业，但成分有交叉（如 `500电子` 的股票也属于 `sw:801080 电子`）；
* **处理原则**：不做跨层级加总、不做「板块池」混合统计，所有统计按 `board_id` 分行；
  `board_master.level` 明确区分 `L1`(41) / `L2`(10)，`board_id` 前缀保持 `csi:`。

### 1.4 数据补拉与两表同步扩展

| 项目 | 结果 |
| :--- | :--- |
| `index_daily` | 新增 10 个代码，18,151 行，2019-06-03 ~ 2026-11-24 |
| `csi_industry_weight` | 新增 10 个代码的逐期权重，21,260 行（按年切片避开单次 7000 行上限） |
| `board_master` | 51 行（申万 L1 31 + 中证 L1 10 + 中证 L2 10） |
| `board_trend` | 85,170 行 / 51 板块 / 首日核心指标完整率 100% |
| `board_breadth` | 84,971 行（`csi_exact` 20 板块 + `sw_upper_bound` 31 板块） |

趋势与广度**同时**扩展，复权、ST/退市剔除、官方日线口径与一级完全一致
（价格用官方指数点位，广度用 `close_bwd` 后复权价 + 当期权重截面）。

---

## 2. 信号条件定义（任务 2）

### 2.1 三类信号（14 个）

| signal_id | 名称 | 类型 | 触发条件 |
| :--- | :--- | :--- | :--- |
| `trend_ma_bull` | 均线多头排列 | trend | `close > ma5 > ma20 > ma60` |
| `trend_ma_bear` | 均线空头排列 | trend | `close < ma5 < ma20 < ma60` |
| `trend_ret20_high` | 20 日涨幅高档 | trend | `ret20` 分位 ≥ 80% |
| `trend_ret20_low` | 20 日涨幅低档 | trend | `ret20` 分位 ≤ 20% |
| `trend_ret60_high` | 60 日涨幅高档 | trend | `ret60` 分位 ≥ 80% |
| `trend_ret60_low` | 60 日涨幅低档 | trend | `ret60` 分位 ≤ 20% |
| `breadth_up_high` | 上涨占比高档 | breadth | `up_ratio` 分位 ≥ 80% |
| `breadth_up_low` | 上涨占比低档 | breadth | `up_ratio` 分位 ≤ 20% |
| `breadth_nh20_high` | 20 日新高占比高档 | breadth | `new_high_20_ratio` 分位 ≥ 80% |
| `breadth_nh20_low` | 20 日新高占比低档 | breadth | `new_high_20_ratio` 分位 ≤ 20% |
| `breadth_a60_high` | 站上 60 日线占比高档 | breadth | `above_ma60_ratio` 分位 ≥ 80% |
| `breadth_a60_low` | 站上 60 日线占比低档 | breadth | `above_ma60_ratio` 分位 ≤ 20% |
| `combo_bull_high` | 趋势多头 + 广度高档 | combo | `ma_align=bull` AND `above_ma60_ratio` 高档 |
| `combo_bear_low` | 趋势空头 + 广度低档 | combo | `ma_align=bear` AND `above_ma60_ratio` 低档 |

**为什么组合信号只用 `above_ma60_ratio`**：它是「参与度」最直接的度量（多少成分股还在 60 日线上），
与均线排列的「方向」互补；若用 `up_ratio` 组合，信号会退化成当天涨跌的函数，与「趋势」高度重合。

### 2.2 评价指标

* 超额收益 = 板块未来 h 日收益 − 基准未来 h 日收益，`h ∈ {5, 10, 20, 60}`；
* 基准：`000300.SH`（沪深300）与 `000985.CSI`（中证全指），**分别统计、不取平均**；
* 分布字段：`n_samples / mean / median / p10 / p25 / p75 / p90 / std / win_rate`；
* 对照组：同板块同期间的 `baseline_days`（未触发日）分布。

---

## 3. 分位窗口与 `min_periods` 规则

```python
QUANTILE_WINDOW = 250
QUANTILE_MIN_PERIODS = 60
series.rolling(QUANTILE_WINDOW, min_periods=QUANTILE_MIN_PERIODS).rank(pct=True)
```

* 前 250 个交易日：窗口内观测数从 60 逐步涨到 250，行为等价于**扩张窗口**（用当时已有的全部历史）；
* 满 250 日后：自动切换为**固定 250 日滚动窗口**；
* 前 59 个交易日：NaN，信号强制置 `False`（不把「算不出分位」当低档）；
* 全程 `rolling` 只回看，不存在未来数据。

**禁止的两种写法**：

| 写法 | 后果 |
| :--- | :--- |
| `min_periods=250` | 前 250 个交易日全空 → 2020 年整年没有分位信号，子区间统计被压缩成 2021 年起 |
| 用后续年份回填 2020 年窗口 | 未来函数，2020 年的档位会带上 2021 年的信息 |

实测：首个有效分位日 **2020-04-02**（Layer 3 起点 2020-01-02 之后第 60 个交易日），
2020 全年分位填充率 75.4%，2020 上半年 48.9%（1~3 月按规则为空）。

---

## 4. `events` / `active_days` 去重规则

| 口径 | 定义 | 用途 |
| :--- | :--- | :--- |
| `active_days` | 所有满足信号的交易日 | 反映信号「占了多少时间」，仅作参考 |
| `events` | 状态由 `False → True` 的**首次触发日**；状态持续期间（含冷却期）的重复触发日不计 | **样本量的唯一判定口径** |

实现：`event = signal & ~signal.shift(1)`（按板块分组、按交易日排序）。

**为什么必须去重**：均线排列、60 日动量高档这类信号一旦成立会连续几十天成立。
实测 `trend_ret60_high` 的 `active_days / events` 达 **9.46 倍**，单板块极值 **24.90 倍**
（`csi:000989.SH`：10 个事件对应 249 个触发日）。若按 active_days 计样本，
样本量被虚增 10~25 倍，胜率的置信区间会被严重高估。

**样本不足标注**：`events < 30` 即打 `insufficient_sample=True`；实测 192 个组合不足。

**pooled 口径**：单板块 events 不足时，按 caliber 合并全板块输出 `pooled_events` /
`pooled_active_days`，并强制 `sample_kind='pooled'`、`board_id='pooled:<caliber>'`，
**禁止与单板块结果混读**。

---

## 5. 尾部截断规则

* `fwd_ret_h = close.shift(-h) / close - 1`，数据末端自然产生 NaN；
* **不做任何局部收益替代**：如果只剩 12 个交易日，20 日/60 日收益一律 NaN，不会用 12 天收益冒充；
* 统计时 `values[~np.isnan(values)]` 剔除，各口径样本数以剔除后为准；
* 自动校验（报告第 5 节）：每个板块的 `fwd_ret_h` 非空行数必须严格等于 `总行数 − h`，
  51 板块 × 4 窗口 = 204 组全部一致。

---

## 6. as-of 纪律

| 对象 | 规则 |
| :--- | :--- |
| 分位档位 | 只用触发当日及之前的观测（`rolling` 天然满足） |
| 板块成分 | 用 `board_breadth` 的当期权重截面（P2 已实现：`index_weight` 逐期 as-of 匹配） |
| 未来收益 | 只用触发日之后真实发生的价格，窗口不足即 NaN |
| 复权 | `close_bwd = close × adj_factor`（后复权，物理固化在 Layer 2），除权不产生假跌破 |

**专项验证**（报告第 6 节）：随机抽 1 个板块 × 1 个历史日，绕开信号层直接用 `board_trend`
的 `ret20` 重算分位，与落盘值比对差异 0；同时给出「若误用全序列排名」的对照值证明该检验有区分力。

---

## 7. 子区间划分

| 区间 | 起止 | 说明 |
| :--- | :--- | :--- |
| `full` | 2020-01-02 ~ 最新 | 全区间 |
| `2020-2022` | 2020-01-02 ~ 2022-12-31 | 含 2021 核心资产行情、2022 熊市 |
| `2023-2026` | 2023-01-01 ~ 最新 | 含 2024-02 小微盘流动性危机、2024-09 反转 |

三套统计**同一次计算**产出（分位、事件掩码都在全历史上算一次，再按日期切分），
避免「分段重算导致分位口径漂移」。稳定性判定：`|胜率差| > 10pp` 记 `unstable`，
且只在两段 `events ≥ 30` 时才算 `eligible`。

---

## 8. Layer 4 表 Schema

### 8.1 `signal_stats`（`data/findings/signal_stats/`）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `signal_id` / `signal_label` / `signal_family` | str | 信号标识、中文名、类别（trend/breadth/combo） |
| `caliber` | str | `csi_exact` / `sw_upper_bound`（严格隔离） |
| `board_id` / `board_name` / `level` | str | 板块标识、名称、层级（L1/L2/pooled） |
| `sample_kind` | str | `board` / `pooled` |
| `sample_scope` | str | `events` / `active_days` / `baseline_days` / `pooled_events` / `pooled_active_days` |
| `benchmark` | str | `000300` / `000985` |
| `horizon` | int | 5 / 10 / 20 / 60 |
| `period` | str | `full` / `2020-2022` / `2023-2026` |
| `n_samples` | int | 有效样本数（已剔除 NaN） |
| `mean_excess` / `median_excess` | float | 超额收益均值 / 中位数 |
| `p10` / `p25` / `p75` / `p90` | float | 分位数 |
| `std_excess` | float | 标准差 |
| `win_rate` | float | 超额 > 0 的比例 |
| `insufficient_sample` | bool | `events < 30`（仅 events 口径标注） |
| `stat_start` / `stat_end` | str | 该行统计覆盖的日期范围 |
| `fetched_at` / `year` | str/int | 血缘与分区 |

主键：`(signal_id, caliber, board_id, benchmark, horizon, period, sample_scope)`。

### 8.2 `signal_stability`（`data/findings/signal_stability/`）

`signal_id, signal_label, signal_family, caliber, board_id, benchmark, horizon,
win_rate_p1, win_rate_p2, win_rate_diff_pp, n_p1, n_p2, insufficient_p1, insufficient_p2,
unstable, unstable_pp_threshold, eligible, fetched_at, year`

### 8.3 `signal_correlation`（`data/findings/signal_correlation/`）

`caliber, signal_a, signal_b, corr, n_obs, fetched_at, year`
（0/1 指示序列的 Pearson 相关，等价 phi 系数）

### 8.4 `caliber_diff`（Layer 3：`data/research/caliber_diff/`）

`trade_date, caliber_pair, csi_mean_up_ratio, sw_mean_up_ratio, diff_pp, abs_diff_pp,
over_streak, alert, threshold_pp, persist_days, source, fetched_at, year`

**禁止字段**：任何 `score / rank / recommendation / rating / target_price / buy / sell`
语义字段。由 `tests/test_signals_p3.py::TestFindingsSchema` 强制校验。

---

## 9. 监控、调度与例行化

| 机制 | 实现 | 触发 |
| :--- | :--- | :--- |
| 双口径差值监控 | `research/monitor.py::compute_caliber_diff` | 每次 `refresh_all()` |
| Layer 3 幂等 | `research/idempotent.py` + `refresh_layer3.py --check-idempotent` | 手动 / CI |
| Layer 4 幂等 | `refresh_findings.py --check-idempotent`（指纹比对） | 手动 / 每周任务 |
| 交易日增量 | `schedule_daily.py`（`--findings auto` 默认周五刷 Layer 4） | 周一~周五 15:30 |
| 数据质量门禁 | P1 的四道门禁（主键/日历/财务顺序/行数骤降） | 每次同步 |

Layer 4 只读上游，任何情况下不写回 Layer 1~3（单测 `TestFindingsSchema` 校验 targets
只落在 `findings` 层）。

---

## 10. 与 P2 的口径差异清单（只写 P3，不改 P2 文档）

| 项 | P2 | P3 |
| :--- | :--- | :--- |
| 板块数 | 41（申万 31 + 中证 10） | 51（+ 中证 L2 10） |
| 时间上限 | 各表按自身数据源 | 统一 `latest_published_date()`（个股行情锚点） |
| 越界行 | 无清理 | 重算后 `prune_after` |
| 双口径关系 | 严格隔离 | 严格隔离 + 差值监控与告警 |
| 板块层级 | 全部 L1 | `board_master.level` 区分 L1/L2 |
| 新产出 | Layer 3 | Layer 4（findings） |

P0/P1/P2 已验收文档与历史产物**未改动**（`docs/P0_*`、`docs/P1_*`、`docs/P2_*` 时间戳保持原样）；
口径变化全部写在本文件。

---

*本文件为 P3 设计说明，验收结论见 `docs/P3_ACCEPTANCE_REPORT.md`（由脚本自动生成）。*
