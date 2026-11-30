# Invest 2.0 — P2 板块研究层设计说明

> 对应阶段：P2（板块趋势 / 板块广度 / 板块催化线索）
> 上游：`docs/P0_DESIGN.md`（数据底座）、P1 验收报告（数据落地）、`docs/MASTER_PLAN_V1.1.md`（工程总纲）
> 本文件只描述**已落地**的设计。P2 不做单因子收益实证、不做个股评分、不做预测模型、不做前端。

---

## 1. 分层与边界

```text
Layer 1 raw/         供应商原样（按抓取键分片）
Layer 2 normalized/  统一编码 + 复权固化（stock_daily_bwd）
Layer 3 research/    研究产物：board_trend / board_breadth / news_board_signal
                     + research.duckdb（复权视图）
SQLite meta.db       身份、成员版本（board_member_version）、板块主表（board_master）、采集审计
```

**铁律**：Layer 3 只读 Layer 2，绝不回写覆盖。任何口径变化写在本文件，不改历史产物。

| 目录 | 内容 | 主键 |
| :--- | :--- | :--- |
| `data/research/board_trend/year=YYYY/` | 板块趋势（41 个板块 × 逐日） | `(trade_date, board_id)` |
| `data/research/board_breadth/year=YYYY/` | 板块广度（双口径） | `(trade_date, board_id, caliber)` |
| `data/research/news_board_signal/year=YYYY/` | 新闻催化线索（日 × 板块） | `(trade_date, board_id)` |
| `data/research/research.duckdb` | `v_close_bwd` / `v_close_fwd` 视图 | - |
| `data/normalized/stock_daily_bwd/` | 后复权价（物理固化） | `(trade_date, ts_code)` |

---

## 2. 复权口径（已拍板，不得改动）

| 口径 | 计算 | 存放 | 用途 |
| :--- | :--- | :--- | :--- |
| 后复权 `close_bwd` | `close × adj_factor` | **物理固化** 到 `normalized/stock_daily_bwd` | 所有收益率、均线、回撤、广度 |
| 前复权 `close_fwd` | `close_bwd ÷ 最新交易日 adj_factor` | **DuckDB 视图** `v_close_fwd` | 仅展示，不落 Parquet |
| 未复权 `close` | 原始收盘 | `normalized/stock_daily` | 与后复权互校 |

为什么后复权能物理固化：Tushare 的 `adj_factor` 是**累计因子**，除权只追加新行、不改历史行；因此
`close_bwd` 历史值永不变化，可以安全固化。前复权的分母随最新交易日滚动，写死就会被反复覆写、
破坏 P1 的增量幂等，所以只做视图。

自洽性校验（`tests/test_adjust.py` + 报告第 3 节）：

* 最新交易日 `close_fwd == close`（分母即当日因子），全市场最大绝对偏差应 < 1e-6；
* 除权日原始收盘有跳空，`close_bwd` 无跳空（假跌幅被因子抵消）。

已知限制：部分北交所标的无 `adj_factor`，按 1.0 处理（等价未复权），在 `materialize_close_bwd()`
返回的 `missing_adj_rows` 中计数披露。

---

## 3. 板块体系（两条线，禁止混算）

| 线 | 数量 | 收益来源 | 成员来源 | 口径标签 |
| :--- | :--- | :--- | :--- | :--- |
| 申万 | 31 个 SW2021 L1 | 官方 `sw_daily` | `sw_member_snapshot` 快照 + `in_date` 近似 | `sw` / `sw_snapshot` / `caliber=sw_upper_bound` |
| 中证 | 10 个一级行业 | 官方 `index_daily` | `csi_industry_weight` 逐期真实权重 | `csi` / `csi_exact` / `caliber=csi_exact` |

* `board_id` 格式：`sw:801780.SI`、`csi:000932.SH`，前缀即口径，物理上不可能撞车；
* `board_master` 表登记 `caliber / level / index_code / price_source / member_caliber`；
* L2/L3 表结构已预留（`level` 字段），但 P2 不强行合成无数据的主题板块。

**中证二级行业实测**：已用 `index_weight` 抽测非一级行业代码，结果见 P2 验收报告第 7 节；
无论是否可用，都只在报告中记录，不阻断主线。

---

## 4. Layer 3 表 Schema

### 4.1 `board_trend`

| 字段 | 说明 |
| :--- | :--- |
| `trade_date` / `board_id` / `caliber` | 主键与口径 |
| `close` | 板块指数收盘（官方）或合成指数点位 |
| `ma5 / ma10 / ma20 / ma60 / ma120` | 均线系统 |
| `ma_align` | `bull`（收盘>MA5>MA20>MA60）/ `bear` / `mixed` |
| `ret5 / ret10 / ret20 / ret60` | 区间涨幅 |
| `excess_000300_20/60`、`excess_000985_20/60` | 相对沪深300、中证全指的超额（两条分别算，不取平均） |
| `drawdown60` | 60 日最大回撤（当前值/60日最高-1） |
| `amount` / `amount_pct20` | 成交额与其近 20 日分位 |
| `price_source` | `official` 或 `synthetic_float_mv` |
| `source` / `fetched_at` / `year` | 血缘与分区 |

### 4.2 `board_breadth`

| 字段 | 说明 |
| :--- | :--- |
| `trade_date` / `board_id` / `caliber` | 主键（`csi_exact` / `sw_upper_bound`） |
| `raw_member_count` | 过滤前成员数（审计用） |
| `valid_member_count` | 剔除 ST/退市后且有价格的成员数 |
| `up_ratio` | 上涨家数占比（仅 valid 成员） |
| `new_high_20_ratio` / `new_high_60_ratio` | 创 20/60 日新高占比 |
| `above_ma20_ratio` / `above_ma60_ratio` | 站上 MA20/MA60 占比 |
| `median_ret` | 成员日收益中位数 |
| `upper_bound` | 布尔，申万口径恒 True（由校准推导，不硬编码） |

### 4.3 `news_board_signal`

| 字段 | 说明 |
| :--- | :--- |
| `trade_date` / `board_id` | 主键 |
| `news_count` / `news_ids` / `titles` | 条数、新闻 ID 列表、标题摘要（最多 5 条） |
| `matched_stock_count` | 关联个股数 |
| `caliber` | `sw` / `csi` |

**没有任何情绪、重要性、置信度、权重字段**，测试 `test_news_link.py::test_output_has_no_scoring_columns` 强制校验。

---

## 5. 双轨广度规则

```text
csi_exact      = csi_industry_weight 最近一期截面（as-of，禁止未来函数）
                 成分变更按月频发生，交易日之间保持不变
sw_upper_bound = in_date <= D 的全部申万成分，剔除「D 之前已退市」与「D 当日为 ST」
                 因拿不到 out_date，会多算「调出行业但未退市」的股票 → 上界
```

* 两套口径 **不同表合并、不取平均**；`caliber` 字段是唯一区分依据；
* 上界的实证：三个历史截面上申万平均成分数系统性高于中证（报告第 2 节给出差值）；
* `upper_bound` 标记由 `caliber` 推导（`label == 'sw_upper_bound'`），不是常量写死。

### ST / 退市剔除

* ST：`st_intervals`（P1 用 `namechange` 重建）展开为 `(ts_code, trade_date)` 集合，O(1) 判定；
* 退市：`delist_info.delist_date`（P1 用 daily 最后交易日近似）≤ 当日即剔除；
* 同时保留 `raw_member_count`，便于审计「过滤掉了多少」。

---

## 6. 实体链接规则

1. 词典来源：`instrument_master.name`（长度 ≥ 3 才收录，避免「银行」「中国」这类泛词）；
2. 匹配顺序：6 位股票代码精确命中 → 名称命中（长名优先）；
3. 个股 → 板块：申万（当期 `sw_member_raw`）+ 中证（最近一期权重截面）双标签；
4. 聚合粒度：`交易日 × 板块`，保留 `news_id` 与原文链接；
5. **只做链接与计数**，不做情绪、重要性、事件因果判断。

采集侧沿用 P0 红线：串行并发 1、同域名随机 3~5 秒、每日上限 10 次、403/429/验证码立即熔断，
`providers/eastmoney_news.py` 一行未改。

---

## 7. 调度入口

```bash
python scripts/schedule_daily.py                 # 处理最近一个已发布交易日
python scripts/schedule_daily.py --date 2026-11-24
python scripts/schedule_daily.py --replay 3      # 回放最近 3 个交易日
```

单次执行链路：

```text
交易日历驱动 → 7 个日频数据集增量（幂等）→ 逐批质量门禁
→ 申万成分快照（当日）→ Layer 3 增量刷新（趋势/广度/新闻）
→ ingestion_runs 记录请求数/成功键/失败键/耗时
```

* 失败自动重试（引擎内 3 次）；数据集级 `calendar_gap` 门禁会暴露缺口；
* 无长驻服务：用 Windows 计划任务或 cron 调用即可，退出码非 0 表示有失败；
* Layer 3 刷新默认只重算最近 45 个交易日（内部仍带 120 日 lookback），避免每次全量重算。

---

## 8. P2 明确不做的事

* 不做单因子/多因子收益预测实证（顺延 P3/P4）；
* 不做个股 Opportunity Score、权重公式、选股/选 ETF 推荐；
* 不做前端业务页面，FastAPI 仍只有 `/health`；
* 不把申万上界口径与中证精确口径合并、取平均或互相替代；
* 不自动进入 P3。
