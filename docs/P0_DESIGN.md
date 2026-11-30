# Invest 2.0 — P0 工程设计说明

> 对应阶段：P0（数据底座与真实接口审计）  
> 上游蓝图：`docs/MASTER_PLAN_V1.1.md`（工程总纲 V1.1）  
> 本文件只描述**已落地**的设计；评分模型、收益预测、前端业务页面均不在 P0 范围。

---

## 1. 工程目录与职责边界

```text
D:/Invest2/
├── backend/
│   ├── app/
│   │   ├── core/        config.py（唯一配置入口）timeutil.py（时间规范）
│   │   │                logging.py  instrument_id.py（统一身份）
│   │   ├── db/          models.py（SQLite 元数据）sqlite.py（引擎/建表）
│   │   │                lake.py（Parquet+DuckDB）repositories.py（仓储）
│   │   ├── providers/   tushare_client.py  eastmoney_news.py
│   │   │                news_linker.py  announcement_adapters.py  base.py
│   │   └── schemas/     instrument.py  news.py  audit.py（Pydantic v2 契约）
│   └── main.py          FastAPI，仅 /health
├── data/
│   ├── raw/             Layer 1 原始落盘（tushare_sample/、news_sample/、*_audit_result.json）
│   ├── normalized/      Layer 2 标准化层（P0 建目录，P1 填充）
│   ├── research/        Layer 3 研究层（P0 建目录，P2+ 填充）
│   └── meta.db          SQLite 元数据（身份四表 + 新闻 + 采集审计）
├── scripts/             init_db / audit_tushare / audit_news / build_p0_report
├── tests/               单元测试（身份映射、去重、熔断、/health、数据湖）
└── docs/                P0_DESIGN.md、P0_AUDIT_REPORT.md、MASTER_PLAN_V1.1.md
```

**分层铁律**

| 层                     | 存放内容                              | 存储              | 禁止             |
| :-------------------- | :-------------------------------- | :-------------- | :------------- |
| SQLite `meta.db`      | 身份、别名、映射、变更事件、新闻结构化、采集审计          | 行级事务            | 存行情/财务/成分等时序大表 |
| Layer 1 `raw/`        | 供应商原样字段 + `source` + `fetched_at` | Parquet / JSONL | 改写语义、覆盖式回填     |
| Layer 2 `normalized/` | 统一 `instrument_id`、时间规范化、字段重命名    | Parquet         | 混入未审计字段        |
| Layer 3 `research/`   | 特征、快照、模型产物                        | Parquet         | 直接对接原始供应商字段    |

P0 阶段只落 Layer 1（真实样本）+ SQLite 元数据，Layer 2/3 只建目录不填数据，避免在数据口径未验证前制造"假标准化"。

---

## 2. 统一 `instrument_id` 映射机制

### 2.1 ID 结构

```text
<type>:<exchange>:<symbol>
stock:SSE:600000      etf:SSE:510300      index:CSI:000300
sw:SW:801010          future:SHFE:CU2412  theme:USR:ai_compute
```

- `type` 仅允许 `stock / etf / index / sw / theme / future`（`INSTRUMENT_TYPES` 白名单）；
- `exchange` 统一大写，Tushare 后缀映射：`SH→SSE, SZ→SZSE, BJ→BSE, SI→SW, SHF→SHFE, ZCE→CZCE, CFX→CFFEX, GFE→GFEX`；
- `symbol` 统一大写去空格（`CU2412.SHF` → `CU2412`）；
- **ID 一经生成不可变**。改名、改代码、迁板、退市一律写事件，不重写历史 ID。

### 2.2 四表分工

| 表                             | 回答的问题           | 关键字段                                                                                                                                               |
| :---------------------------- | :-------------- | :------------------------------------------------------------------------------------------------------------------------------------------------- |
| `instrument_master`           | 这个标的是谁？现在什么状态？  | `instrument_id`(PK)、`instrument_type`、`exchange`、`symbol`、`name`、`provider`、`provider_code`、`valid_from`、`valid_to`、`status`、`source`、`fetched_at` |
| `instrument_aliases`          | 新闻里出现的这个名字是谁？   | `instrument_id`、`alias`、`alias_type`(name/industry/old_code)、`valid_from/valid_to`                                                                 |
| `instrument_history`          | 它什么时候改名/退市/迁板？  | `event_type`(rename/code_change/delist/…)、`effective_date`、`old_value`、`new_value`                                                                 |
| `instrument_provider_mapping` | 供应商代码怎么换成本地 ID？ | `provider`、`provider_code`、`is_primary`、`valid_from/valid_to`                                                                                      |

解析顺序（`InstrumentRepository.resolve`）：先查映射表（支持历史失效代码），再退回主表的 `provider + provider_code`；两者都不中才判为未知标的——**绝不模糊匹配代码**。

### 2.3 回填与新增的区别

- 新增标的：`master` 插一行 + `aliases` 插名称 + `mapping` 插主代码；
- 事实补全：同 ID 重复写入时只更新 `name/status/valid_to/fetched_at`，不覆盖已确认的 `valid_from`；
- 状态变化：`status` 变更必须同步写 `history` 事件（P0 已留接口，退市日期字段缺失时 `effective_date=unknown`，见审计报告第 9 节）。

---

## 3. SQLite 核心表 DDL

```sql
CREATE TABLE instrument_master (
    instrument_id   VARCHAR(64) PRIMARY KEY,
    instrument_type VARCHAR(16) NOT NULL,
    exchange        VARCHAR(16) NOT NULL DEFAULT 'unknown',
    symbol          VARCHAR(32) NOT NULL,
    name            VARCHAR(128) NOT NULL DEFAULT '',
    provider        VARCHAR(32) NOT NULL DEFAULT 'unknown',
    provider_code   VARCHAR(32) NOT NULL DEFAULT '',
    valid_from      VARCHAR(32) NOT NULL DEFAULT 'unknown',
    valid_to        VARCHAR(32) NOT NULL DEFAULT 'unknown',
    status          VARCHAR(16) NOT NULL DEFAULT 'active',   -- active/delisted/suspended/pending/unknown
    source          VARCHAR(64) NOT NULL DEFAULT 'unknown',
    fetched_at      VARCHAR(32) NOT NULL DEFAULT 'unknown',
    recorded_at     VARCHAR(32) NOT NULL,
    updated_at      VARCHAR(32) NOT NULL,
    extra_json      TEXT,
    CONSTRAINT uq_master_provider_code UNIQUE (provider, provider_code)
);
CREATE INDEX ix_master_type_status ON instrument_master (instrument_type, status);

CREATE TABLE instrument_aliases (
    alias_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id VARCHAR(64) NOT NULL REFERENCES instrument_master(instrument_id),
    alias         VARCHAR(128) NOT NULL,
    alias_type    VARCHAR(24) NOT NULL DEFAULT 'name',
    source        VARCHAR(64) NOT NULL DEFAULT 'unknown',
    valid_from    VARCHAR(32) NOT NULL DEFAULT 'unknown',
    valid_to      VARCHAR(32) NOT NULL DEFAULT 'unknown',
    recorded_at   VARCHAR(32) NOT NULL,
    fetched_at    VARCHAR(32) NOT NULL DEFAULT 'unknown',
    CONSTRAINT uq_alias_unique UNIQUE (instrument_id, alias, alias_type)
);
CREATE INDEX ix_alias_instrument ON instrument_aliases (instrument_id);
CREATE INDEX ix_alias_text ON instrument_aliases (alias);

CREATE TABLE instrument_history (
    history_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id  VARCHAR(64) NOT NULL REFERENCES instrument_master(instrument_id),
    event_type     VARCHAR(32) NOT NULL,
    effective_date VARCHAR(32) NOT NULL DEFAULT 'unknown',
    old_value      VARCHAR(255),
    new_value      VARCHAR(255),
    detail         TEXT,
    source         VARCHAR(64) NOT NULL DEFAULT 'unknown',
    fetched_at     VARCHAR(32) NOT NULL DEFAULT 'unknown',
    recorded_at    VARCHAR(32) NOT NULL
);

CREATE TABLE instrument_provider_mapping (
    mapping_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id VARCHAR(64) NOT NULL REFERENCES instrument_master(instrument_id),
    provider      VARCHAR(32) NOT NULL,
    provider_code VARCHAR(64) NOT NULL,
    is_primary    BOOLEAN NOT NULL DEFAULT 0,
    valid_from    VARCHAR(32) NOT NULL DEFAULT 'unknown',
    valid_to      VARCHAR(32) NOT NULL DEFAULT 'unknown',
    source        VARCHAR(64) NOT NULL DEFAULT 'unknown',
    fetched_at    VARCHAR(32) NOT NULL DEFAULT 'unknown',
    recorded_at   VARCHAR(32) NOT NULL,
    CONSTRAINT uq_mapping_triplet UNIQUE (provider, provider_code, instrument_id)
);

CREATE TABLE news_articles (
    news_id            VARCHAR(64) PRIMARY KEY,
    title              VARCHAR(512) NOT NULL,
    source             VARCHAR(64) NOT NULL DEFAULT 'unknown',
    source_url         VARCHAR(512) NOT NULL DEFAULT '',
    published_at       VARCHAR(40) NOT NULL DEFAULT 'unknown',
    event_time         VARCHAR(40) NOT NULL DEFAULT 'unknown',
    fetched_at         VARCHAR(40) NOT NULL,
    content_hash       VARCHAR(64) NOT NULL,
    duplicate_group_id VARCHAR(64),
    related_stock      TEXT,
    related_sector     TEXT,
    related_theme      TEXT,
    event_type         VARCHAR(32) NOT NULL DEFAULT 'unknown',
    impact_direction   VARCHAR(16) NOT NULL DEFAULT 'unknown',
    impact_duration    VARCHAR(16) NOT NULL DEFAULT 'unknown',
    evidence_level     VARCHAR(16) NOT NULL DEFAULT 'media',   -- official > media
    summary            TEXT,
    confidence         FLOAT,
    raw_path           VARCHAR(512),
    ingested_at        VARCHAR(40) NOT NULL
);
CREATE INDEX ix_news_hash ON news_articles (content_hash);
CREATE INDEX ix_news_published ON news_articles (published_at);

CREATE TABLE ingestion_runs (
    run_id         VARCHAR(40) PRIMARY KEY,
    source         VARCHAR(64) NOT NULL,
    endpoint       VARCHAR(255) NOT NULL DEFAULT '',
    started_at     VARCHAR(40) NOT NULL,
    finished_at    VARCHAR(40) NOT NULL DEFAULT 'unknown',
    duration_ms    INTEGER,
    request_count  INTEGER NOT NULL DEFAULT 0,
    success_count  INTEGER NOT NULL DEFAULT 0,
    failure_count  INTEGER NOT NULL DEFAULT 0,
    rows_written   INTEGER NOT NULL DEFAULT 0,
    http_status    INTEGER,
    rate_limited   BOOLEAN NOT NULL DEFAULT 0,
    circuit_state  VARCHAR(16) NOT NULL DEFAULT 'closed',
    error_type     VARCHAR(64),
    error_message  TEXT,
    notes_json     TEXT
);
```

时间字段一律 `TEXT`（ISO8601 或 `YYYYMMDD` 或 `unknown`），**不用 SQLite 的 DATETIME**——避免隐式时区转换把 `unknown` 变成 `1970-01-01`。

---

## 4. 时间规范（PIT）落地细则

| 字段                           | 语义              | 格式                    | 缺失处理                            |
| :--------------------------- | :-------------- | :-------------------- | :------------------------------ |
| `fetched_at` / `recorded_at` | 数据进入系统的时刻       | UTC ISO8601（`...Z`）   | 必有，不允许空                         |
| `published_at`               | 媒体发布时间          | 东八区 ISO8601（`+08:00`） | `unknown`                       |
| `event_time`                 | 事件实际发生时间        | 同上                    | 缺省回填 `published_at`             |
| `ann_date` / `f_ann_date`    | 公告日 / 实际公告日（财务） | `YYYYMMDD` 或 ISO      | `unknown`，**禁止用 `end_date` 顶替** |
| `in_date` / `out_date`       | 行业成分纳入/剔除日      | `YYYYMMDD`            | `out_date` 空表示"仍在内"             |
| `valid_from` / `valid_to`    | 标的身份有效期         | ISO                   | `unknown`                       |

回测取数口径固定为 **`f_ann_date <= 交易日`**；`end_date` 只用于报告期识别，禁止用于可得性判断。

---

## 5. 东方财富温和采集：限流 / 熔断 / 安全配置

### 5.1 限流

| 措施          | 实现                                                                                     |
| :---------- | :------------------------------------------------------------------------------------- |
| 串行并发=1      | 单线程 `requests.Session`，无任何线程池/异步                                                       |
| 同域名间隔 3~5 秒 | `_throttle()`：`random.uniform(NEWS_MIN_INTERVAL, NEWS_MAX_INTERVAL)`，扣除已耗时后 sleep      |
| 每日请求上限      | `NEWS_DAILY_REQUEST_LIMIT`（原型 10）；跨进程用 `ingestion_runs.request_count` 累计当日已用，启动时计算剩余预算 |
| 只取列表页       | 2 页 × 30 条，不抓正文详情、不滚动翻页                                                                |

### 5.2 熔断（`providers/base.py::CircuitBreaker`）

```text
CLOSED --403/429/验证码/超时--> OPEN(backoff = base * 2^(n-1), 上限 max) 
OPEN   --冷却结束--> HALF_OPEN（只放一次试探）--成功--> CLOSED
```

- 默认 `failure_threshold=1`：反爬类失败**一次即开路**，不做"重试几次试试看"；
- 退避状态持久化到 `data/raw/circuit_state.json`，重启进程不会立刻再撞墙；
- 每次开路/恢复都写入 `ingestion_runs`（`circuit_state`、`rate_limited`、`error_type`、`error_message`），可审计；
- **禁止**：UA 轮换、代理/IP 轮换、验证码识别、伪造 Referer 绕过。

### 5.3 安全配置

- `TUSHARE_TOKEN` 只从 `.env` / 环境变量读取，代码内不出现默认值；`/health` 只回显"是否已配置"，**不回显 Token**；
- `.env`、`key.txt`、`data/`、`*.parquet`、`meta.db` 全部写入 `.gitignore`；
- 外发请求仅 `api.tushare.pro` 与 `finance.eastmoney.com` 两个域名，无第三方中转；
- `HTTP_TRUST_ENV=false` 默认不继承系统代理，防止本机残留失效代理导致的静默失败。

---

## 6. 官方公告 / 政策源接入规划（P0 只留契约）

`providers/announcement_adapters.py` 已定义统一契约 `AnnouncementSourceAdapter`（输入标的+时间窗，输出 `AnnouncementItem`，字段与 `news_articles` 对齐，`evidence_level="official"`），并写死接入约束：`min_interval_seconds=5`、`max_requests_per_day=50`、`requires_robots_check=True`。


| 源 | 用途 | 计划接口 | 优先级 |
| :--- | :--- | :--- | :--- |
| 巨潮资讯 | 上市公司公告原文、定期报告 | `/new/hisAnnouncement/query`（stock + 日期区间分页） | P3 首要 |
| 上交所 / 深交所 / 北交所 | 监管信息、问询函、停复牌 | 官网公告栏目 JSON | P3 |
| 发改委 / 工信部 / 统计局 | 政策文件、产业与宏观统计 | 官网 RSS/JSON | P3 |
| 中证指数 / 国证指数 | **行业指数历史成分与权重**（申万缺失成分的替代源） | 指数成分文件 | P1 提前 |

P0 不实现抓取的原因：这些站点结构差异大且频控严格，先定契约可避免后续返工；同时 P0 的验收目标只是"证明媒体线索可用"，证据链的官方核验属于 P3。

---

## 7. 关键实现选择与理由

| 选择 | 理由 |
| :--- | :--- |
| Tushare 直连 HTTP，不用官方 SDK | SDK 吞掉 HTTP 状态码与原始错误码，而 P0 审计必须区分"无权限/频次超限/接口名错" |
| 分段拉取（`_pull_windowed`） | 实测 `daily` 单次上限 6000 行、`fut_daily` 2000 行，不分段会静默截断并把"最早日期"算错 |
| 数据发布日探测（`_resolve_data_date`） | 交易日历的"最近交易日"≠"数据已发布日"，15:00 前当日行情为空，直接查会误判为无数据 |
| 新闻去重三把锁 | `news_id` 防重复抓取，`source_url` 防同址改标题，`content_hash` 防跨源转载 |
| 审计结果为 JSON、报告为渲染产物 | 结论必须可复算；改口径只改脚本重跑，不允许手改报告 |
| 实体链接只做词典命中 | P0 不引入语义模型：宁可漏判，不可把"银行板块"错配成个股 |

---

## 8. P0 明确不做的事

* 不做 Opportunity Score、权重公式、任何选股/选 ETF 推荐；
* 不做收益预测、回测、概率校准；
* 不做前端业务页面（仅 `/health`）；
* 不部署常驻服务、不配置调度；
* 不调用 Tushare 额外付费的 `news` / `anns_d`；
* 不把东方财富当行情源，不绕过任何反爬机制。

以上内容的边界在 `tests/`、`scripts/` 与本文档中保持一致，P1 立项前不得越过。
