# Invest 2.0 — P8 观察看板与全品种三维状态排行榜 设计说明

> 本文件是 P8 的设计与口径锁文档。**任何页面字段的解释以本文件为准**，
> 前端文案不得比本文件更宽松，也不得自行新增口径。

## 0. P7 交接三笔（先落这里，再谈设计）

### 0.1 交接#1：P7 报告 9.5 节勘误

P7 报告 9.5 原写「结论『ETF ≥ 板指 > 个股』在扣掉分红顺风后仍然成立」，**这是错的**。
按 9.4 的 +1.58pp/年 分红口径差，ETF 的 +6.52pp 扣掉顺风后约 +4.94pp，
**落后板指约 1.1pp/年**。正确排名：

```
板指 > ETF > 个股
```

由此必须独立写明一条结论：**「ETF 优先」的依据是可执行性，不是收益优势。**
ETF 是唯一能在不承受个股执行摩擦的前提下拿到板块 beta 的载体；它相对板指少的
**约 1.1pp/年**，正是 ETF 的实现成本（管理费 + 跟踪误差 + 21% 板块-期无 ETF 只能持现金）。

> **2026-11-30 勘误（P9 口径止血）**：上面这段里的两个「1.1pp/年」**已作废**。
> 旧数字建立在「用 2026 年存活 ETF 名单回看历史」的候选池上；改为按调仓日 as-of
> 重建后，IS 段有 **15.35% 的板块-期根本没有可执行 ETF**，ETF 净超额从 +6.52pp
> 降到 **+2.63pp**，与板指 +6.06pp 差 **3.43pp/年**。排名 `板指 > ETF > 个股` 仍成立，
> 但「ETF 只落后 1.1pp」把缺口低估了约 3 倍，「21% 板块-期无 ETF」也低估为 15.35%。
> 现行数字不在文档里手写，由 `/api/methodology` 的 `vehicle_evidence` 直接读
> `p7_vehicle_compare`，随每次重跑自动更新。

> 同一节还发现并更正了 9.1 表的一处事实错误：角色特征 `ret20`/`dd20` 原本使用
> **未复权** `stock_daily.close`（P7 的 `roles._price_features` 从一开始就是这么写的）。
> 影响已量化：`ret20` 平均绝对差 0.34pp、`leader` 标签翻转率约 1.2%。
>
> **该问题已于 2026-11-26 修复**（用户指令）：取价改为 `close × stock_adj_factor`，
> **回看窗长度与分位阈值零改动**，随后重算角色快照并重跑 P7 三载体对比与归因。
> 结果：只有 leader 组变化（N=3 净超额 −25.39 → −26.40pp），core / elastic / 全部随机对照
> **一字未动**，板指与 ETF 行完全不变。完整对照见 `docs/P7_ROLE_CALIBER_RERUN.md`。
> 这也反过来证明口径改动的作用域被限制在动量类角色上，没有误伤。

### 0.2 交接#2：三套价格分工（全项目锁定，不得混用）

| 用途 | 取价来源 | 口径 | 用在哪 |
| --- | --- | --- | --- |
| 个股载体收益与持仓估值 | `stock_daily.close × stock_adj_factor` | 后复权 / 全收益（含分红送转） | 个股组合的持有期收益、持仓估值 |
| 角色特征（ret20 / dd20） | `stock_daily.close × stock_adj_factor` | 后复权（**2026-11-26 起**） | 板块内角色分层（leader/core/elastic）的 20 日回看窗特征 |
| 涨跌停与停牌判定 | `stock_daily.close`（未复权）、`stock_limit.up_limit/down_limit`、`stock_suspend` | 当日真实成交价（未复权） | 买入禁涨停、卖出禁跌停；限价本身是当日真实价格，不能复权后再比 |
| ETF 载体收益 | `etf_daily.close × etf_adj_factor` | 全收益（含分红） | ETF 载体收益、载体质量画像的折溢价与跟踪误差 |
| 板指与基准 | `board_trend.close`、`index_daily 000300.SH` | 价格指数（不含分红） | 板块载体收益、全部超额计算的基准 |
| **前端展示价（P8 起）** | `stock_daily.close × (adj_factor_t / adj_factor_latest)` | **动态前复权 `v_close_fwd`**（最新价等于真实价） | 看板 K 线与当前价展示，与回测 bwd 口径分离 |

两条最容易写错的：

1. **涨跌停判定必须用未复权价**——用复权价去比限价会得出错误的「是否封板」。
2. **前复权是除以最新因子**，不是乘。首版写成 `close × (latest/t)` 会把价格放大
   （本阶段实测单只最高偏差 4.2%），已修正并由单测锁定方向（`v_close_fwd ≤ price`）。

### 0.3 交接#3：基准口径声明模板（固化，不许改写）

> 所有超额均对 000300.SH 价格指数计算；个股/ETF 侧为全收益口径，含约 1.5pp/年分红顺风，
> 板指侧不含；超额数字系统性高估个股/ETF 载体约 1.5pp/年。

该字符串定义在 `backend/app/p8/discipline.py::BENCHMARK_DISCLAIMER`，所有接口由
`_envelope()` 强制注入，前端只做原样展示。**前端不允许自己拼一段更短的说辞。**

---

## 1. 架构

```
data/normalized  data/research  data/findings        ← 只读（Layer 1~5）
        │              │              │
        └──────────────┴──────────────┘
                       │  read_parquet（DuckDB in-memory，只建 VIEW）
                 backend/app/p8/views.py
                       │
        ┌──────────────┴───────────────┐
        │                              │
 app/p8/snapshot.py              app/p8/api.py (FastAPI, 全 GET)
 生成 p8_* 展示快照               /api/meta/status  /api/radar
 （唯一写入：新表）               /api/rankings/{boards,etfs,stocks}
        │                        /api/boards/{id}  /api/shadow/ledger
 app/p8/shadow.py                 /api/methodology
 影子账本（只追加）
                       │
              frontend/ (Vue3 + TS + Vite + ECharts 可选)
```

* 单体、无 Redis/Kafka/微服务；DuckDB 以 `:memory:` 连接打开 parquet，**只有 SELECT 与 CREATE VIEW**；
* API 全部 GET，无写方法（OpenAPI 单测强制）；
* 唯一的写入方是 `snapshot.py`（新表）与 `shadow.py`（追加），都由脚本/调度触发，**接口不写库**。

## 2. DuckDB 只读视图

| 视图 | 来源 | 用途 |
| --- | --- | --- |
| `v_board_rank` | research/p8_board_rank | 板块三维状态分位 + 雷达区间 |
| `v_etf_rank` | research/p8_etf_rank | ETF 载体状态 |
| `v_stock_rank` | research/p8_stock_rank | 个股角色与风险标签 |
| `v_dashboard_meta` | research/p8_dashboard_meta | 快照元数据 |
| `v_shadow_log` | research/p8_shadow_log | 影子账本 |
| `v_board_trend` / `v_board_breadth` | research | 详情页曲线 |
| `v_composite` / `v_etf_map` | findings | 强度分位与载体映射 |
| `v_vehicle_compare` / `v_turnover_periods` | findings | P7 参照、W-buffer 轨迹 |
| `v_news_board` / `v_caliber_diff` | research | 新闻线索、双口径监控 |

## 2.1 价格消费方枚举（防「悄悄用错价」）

光靠「记得用复权」不可靠，因此 `price_audit.audit_consumers()` 枚举全部消费复权价的模块，
逐个做**运行时数值断言 + 源码关键行断言**，并接入 `scripts/build_p8_snapshot.py`
（每次例行刷新都跑）：

| 模块 | 消费点 | 断言 |
| --- | --- | --- |
| `p7_engine` | 个股持有期收益/估值 | `close_adj == close × adj_factor` |
| `etf_map` | ETF 载体收益 | 等于复权收益，且不等于未复权收益 |
| `roles` | 角色特征 `ret20` | 与复权口径独立重算一致（同一窗口口径） |
| `p8.snapshot` | 展示价 `v_close_fwd` | `close × adj_t / adj_latest` |
| `backtest` | 板块持有期收益 | 等于板指收盘比（价格指数，**故意不复权**） |

新增模块若绕过复权取价，这张表会多出一行未覆盖，或断言直接失败。

## 3. API 契约

| 方法 | 路径 | 返回要点 |
| --- | --- | --- |
| GET | `/api/meta/status` | 锚点日、逐表新鲜度（`stale` + `reasons`）、双口径差值、市场牛熊（000985 的 60 日趋势） |
| GET | `/api/radar` | W-buffer 四区间、持仓集合、现金空位、映射 ETF、`BURNED_OOS` 标签 |
| GET | `/api/rankings/boards` | 口径/层级/区间/可执行筛选 + 白名单排序 + 分页 |
| GET | `/api/rankings/etfs` | 同上 + 折溢价上限筛选、实现成本提示 |
| GET | `/api/rankings/stocks` | 板块下钻、角色、排雷、关键字筛选 |
| GET | `/api/boards/{board_id}` | 趋势/广度序列、映射 ETF、角色表、新闻、在池轨迹、P7 参照 |
| GET | `/api/shadow/ledger` | 每日冻结流水（`SHADOW_LIVE`） |
| GET | `/api/methodology` | 基准声明、价格分工、成本假设、免责、负面清单 |

排序字段走白名单（`BOARD_SORT` / `ETF_SORT` / `STOCK_SORT`），非法字段返回 400，杜绝 SQL 注入。

## 4. 三维状态分位（明确不是黑盒打分）

三张榜**各自独立**，每张榜给出三组互不加权的 0–100 分位：

| 维度 | 板块榜 | ETF 榜 | 个股榜 |
| --- | --- | --- | --- |
| 强弱 | `strength_pct`（composite_pct）、`trend20_pct`、`trend60_pct`、`breadth_pct` | `strength_pct`、`ret20`、`ret60` | `ret20_pct`、`elastic_np_pct` |
| 风险拥挤 | `crowding_pct`（成交额占比）、`turn_pct`、`leader` 占比 | `premium`（折溢价）、`tracking_error`、`amt20` | `risk_tags`、`leader` 风险区 |
| 估值与载体 | `valuation_pct`（PB）、`ep_pct`、ETF 可执行标签 | 纯度 `overlap`、`board_deviation`（**对板指偏离**，非跟踪误差）、实现缺口 3.43pp/年（见 §0.1 勘误） | `pb_pct`、`ep_pct`、`v_close_fwd` |

**关于「对板指偏离」**：`board_deviation` = ETF 复权日收益与所属板块指数日收益之差的
60 日标准差（年化）。它**不是跟踪误差**——ETF 跟踪的是自己的标的指数，与板块口径指数并非同一个，
因此这个数里同时含成分差异、指数编制差异与折溢价波动；用途是横向比较「这只 ETF 跟板指有多不像」，
不能用来评价基金管理水平。口径页有同一段文字。

**规则**：

1. 分位一律在 `(caliber, level)` 组内计算，**跨口径不可比**；
2. 不做加权、不做综合分、不设「买入分」；
3. 表头固定标注「状态分位（0–100），非预测收益」；
4. 板块榜的 `strength_pct` 直接取 P4 复合信号的 `composite_pct`，不重新定义。

## 5. 影子运行账本

* 落 `data/research/p8_shadow_log`，`segment='SHADOW_LIVE'`，与 P6/P7 的 `BURNED_OOS` 分区**目录级隔离**；
* 每日冻结：区间状态、排名、在池周数、映射 ETF、可执行性；
* **只增不改**：同一交易日已存在记录即跳过（`freeze()` 返回 `already_frozen`），单测锁定；
* 不参与任何历史统计，只等 2027 年起新样本到来时做现场检验。

## 6. 展示口径纪律

1. 展示价统一 `v_close_fwd`，并在口径页声明与回测 `bwd` 分离；
2. 每条超额旁固定输出基准口径声明（由后端注入，前端不改写）；
3. `2024-07-01 ~ 2026-11-24` 的所有输出强制带 `BURNED_OOS`；冻结记录带 `SHADOW_LIVE`；
4. 0–100 表头统一「状态分位（0–100），非预测收益」；
5. 信号状态只用事实性区间词：Top2 进场区 / 持仓区 / Top5 出场区 / 观望；
6. 全站免责：「本看板为研究观察工具，候选信号未经干净样本外确认，不构成任何投资建议」。

## 7. 负面清单

禁止出现在任何接口与页面文案中的语义字段：
`opportunity_score` / `total_score` / `recommendation` / `recommend` / `buy_signal` /
`sell_signal` / `rating` / `target_price` / `综合评分` / `建议买入` / `买入建议`。

放行的客观统计与状态字段：`strength_pct` / `crowding_pct` / `valuation_pct` /
`risk_tags` / `pool_rank` / `role_tags` / `zone_status` 等（见 `discipline.ALLOWED_FIELDS`）。

单测对接口返回体做递归键名扫描，前端构建脚本做源码级扫描。

## 8. 数据新鲜度与过期告警

* 锚点日 = `board_trend` 最新交易日；板块榜锚点与之不一致即 `stale=true`；
* 每张依赖表给 `last_date` / `age_days` / `stale`（阈值 7 个自然日）；
* `stale=true` 时前端顶部状态条标红 + 列出具体表，**不允许静默展示旧数据**。

## 9. P9 待办（本阶段不做）

| 项 | 说明 |
| --- | --- |
| 排雷现金流的年报口径 | 现有用报告期累计 OCF，一季报天然为负，导致排除率偏高；应改年报口径或 OCF/营收比 |
| 角色特征改复权口径 | 需重新预注册后重跑 P7 角色表，不能在看板阶段悄悄替换 |
| 2027 干净 OOS 检验 | 见验收报告第 7 节的预注册草案 |
| ETF 覆盖提升 | 现 31/175 板块有可执行 ETF，其余标记为不可执行，不假装能做到 |
