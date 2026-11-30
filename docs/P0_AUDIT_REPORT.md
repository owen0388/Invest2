# Invest 2.0 — P0 阶段数据底座审计报告

> 本报告由 `scripts/build_p0_report.py` 根据真实接口调用结果自动生成，**不含任何手写结论**。
> 生成时间：`2026-11-25T05:27:31Z`　|　工程根目录：`D:\Invest2`
> 数据源：`data/raw/tushare_audit_result.json`、`data/raw/news_audit_result.json`

## 0. 验收结论

### **CONDITIONAL PASS**

- 存在 1 项 high 级数据缺口（申万历史退出成分（out_date））
- 1 个接口未达 ok（stk_st）
- 核心行情/财务/申万行情主链路可用，缺口可通过替代方案补齐，不阻断进入 P1 的准备

| 维度 | 结果 | 关键证据 |
| --- | --- | --- |
| Tushare 接口 | CONDITIONAL PASS | 47 项检查：ok=46, partial=0, 无权限=0, 失败=1 |
| 新闻采集原型 | PASS | 请求 2 次，成功率 100.0%，增量去重率 100.0% |
| PIT 合规 | 通过 | ann_date 覆盖 100.0%，f_ann_date 覆盖 100.0% |
| 工程独立性 | 通过 | 扫描 33 个 .py，命中旧系统特征 0 处 |
| 已知高风险缺口 | 1 项 | 申万历史退出成分（out_date） |

## 1. 新项目是否完全独立于旧 TDX 系统？

**结论：是。** 全部代码、配置、数据库均新建于 `D:\Invest2`，对旧项目特征（pytdx/TDX 接口、InvestData 库、opportunity_service / radar_trend_v1 / asset_signals 旧评分模块）做全量字符串扫描，命中数见下表。

| 检查项 | 结果 |
| --- | --- |
| 扫描 .py 文件数 | 33 |
| 旧系统特征命中 | 0 |
| 命中明细 | 无 |
| Python 代码行数（backend + tests） | 3817 |
| 目录构成 | backend=22；scripts=5；tests=7；docs=3 |
| 三层数据湖目录 | raw=有；normalized=有；research=有；meta_db=有 |
| 旧 TDX 数据库读取 | 无（未引用任何旧库路径，未安装 tdx 客户端） |
| 外部依赖 | tushare(HTTP 直连) / fastapi / pydantic / sqlalchemy / duckdb / pyarrow / requests |

身份四表已真实写入（`instrument_master` 按类型统计）：

| 类型 | 标的数 |
| --- | --- |
| etf | 3043 |
| stock | 5925 |
| sw | 32 |

元数据六表实际行数（`data/meta.db`）：

| 表 | 行数 |
| --- | --- |
| ingestion_runs | 2 |
| instrument_aliases | 9005 |
| instrument_history | 344 |
| instrument_master | 9000 |
| instrument_provider_mapping | 9000 |
| news_articles | 60 |

## 2. Tushare 5000 积分接口权限矩阵

共实测 **47** 次调用、**30** 个接口，数据发布日 `2026-11-24`（交易日历最近交易日 `2026-11-25`，当日行情尚未发布，滞后 1 天）。

| 分组 | 接口 | 状态 | 返回行数 | 最早日期 | 最新日期 | 单次上限 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| stock | trade_cal | ok | 1839 | 1990-12-19 | 1995-12-31 | - | - |
| stock | trade_cal | ok | 21 | 2026-11-05 | 2026-11-25 | - | - |
| stock | stock_basic | ok | 5581 | 1990-12-19 | 2026-11-23 | - | - |
| stock | stock_basic | ok | 344 | 1990-12-01 | 2023-02-01 | - | - |
| stock | stock_basic | ok | 0 | unknown | unknown | - | - |
| stock | daily | ok | 5576 | 2026-11-24 | 2026-11-24 | - | - |
| stock | daily | ok | 8482 | 1991-04-03 | 2026-11-24 | 6000 | - |
| stock | adj_factor | ok | 8702 | 1991-04-03 | 2026-11-24 | - | - |
| stock | daily_basic | ok | 5576 | 2026-11-24 | 2026-11-24 | - | - |
| stock | daily_basic | ok | 9452 | 1991-04-04 | 2026-11-24 | - | - |
| stock | stk_limit | ok | 5658 | 2026-11-24 | 2026-11-24 | - | - |
| stock | suspend_d | ok | 371 | 2026-09-28 | 2026-11-25 | - | - |
| stock | stk_st | api_not_found | 0 | unknown | unknown | - | 请指定正确的接口名 |
| etf | fund_basic | ok | 3043 | 1998-04-07 | 2026-11-26 | - | - |
| etf | fund_daily | ok | 2212 | 2026-11-24 | 2026-11-24 | - | - |
| etf | fund_daily | ok | 3522 | 2012-05-28 | 2026-11-24 | - | - |
| etf | fund_nav | ok | 3538 | 2012-05-28 | 2026-11-24 | - | - |
| etf | fund_share | ok | 3000 | 2014-08-07 | 2026-11-24 | - | - |
| etf | fund_adj | ok | 2600 | 2016-03-14 | 2026-11-24 | - | - |
| etf | fund_portfolio | ok | 15 | 2026-10-27 | 2026-10-27 | - | - |
| etf | fund_portfolio | ok | 339 | 2026-07-21 | 2026-08-29 | - | - |
| sw | index_classify | ok | 31 | unknown | unknown | - | - |
| sw | index_classify | ok | 134 | unknown | unknown | - | - |
| sw | index_classify | ok | 346 | unknown | unknown | - | - |
| sw | index_classify | ok | 28 | unknown | unknown | - | - |
| sw | index_member_all | ok | 5919 | 1989-11-01 | 2026-11-20 | - | - |
| sw | sw_daily | ok | 3134 | 2014-01-02 | 2026-11-24 | - | - |
| sw | index_weight | ok | 0 | unknown | unknown | - | - |
| sw | index_weight | ok | 300 | 2026-09-30 | 2026-09-30 | - | - |
| financial | income_vip | ok | 47 | 2019-03-29 | 2026-10-31 | - | - |
| financial | income_vip | ok | 47 | 2019-03-07 | 2026-10-24 | - | - |
| financial | income_vip | ok | 42 | 2019-04-25 | 2026-10-21 | - | - |
| financial | income_vip | ok | 44 | 2019-03-13 | 2026-10-29 | - | - |
| financial | income_vip | ok | 45 | 2019-03-28 | 2026-10-30 | - | - |
| financial | income_vip | ok | 55 | 2019-09-18 | 2026-10-28 | - | - |
| financial | balancesheet_vip | ok | 44 | 2019-03-29 | 2026-10-31 | - | - |
| financial | cashflow_vip | ok | 47 | 2019-03-29 | 2026-10-31 | - | - |
| financial | fina_indicator_vip | ok | 51 | 2019-04-25 | 2026-10-31 | - | - |
| financial | forecast_vip | ok | 5461 | 2026-01-05 | 2026-11-09 | - | - |
| financial | express_vip | ok | 1246 | 2026-01-05 | 2026-11-06 | - | - |
| financial | fina_mainbz_vip | ok | 53 | 2024-06-30 | 2026-06-30 | - | - |
| financial | disclosure_date | ok | 5587 | 2026-09-24 | 2026-10-30 | - | - |
| financial | income_vip | ok | 2169 | 2026-04-30 | 2026-04-30 | - | - |
| futures | fut_basic | ok | 3672 | 1995-04-17 | 2026-11-17 | - | - |
| futures | fut_daily | ok | 5561 | 2004-01-02 | 2026-11-24 | 2000 | - |
| futures | fut_wsr | ok | 417 | 2026-11-24 | 2026-11-24 | - | - |
| futures | fut_holding | ok | 2542 | 2026-11-24 | 2026-11-24 | - | - |

**单次返回上限（实测）：**

| 接口 | 实测上限 | 证据 |
| --- | --- | --- |
| daily | 6000 行 | 000001.SZ 全历史单次仅返回 6000 行，改为 3 段拉取后得 8482 行（1991-04-03 起） |
| fund_daily | 6000 行 | 510300.SH 全历史返回 3522 行，未触顶 |
| fut_daily | 2000 行 | CU.SHF 单段返回 2000 行，改为 3 段拉取后得 5561 行（2004-01-02 起） |
| index_weight | 3000 行 | 000300.SH 单次按日期区间最多 3000 行（300 成分 × 10 期） |
| trade_cal | ≥1839 行 | 1990-12-19~1995-12-31 区间返回 1839 行，未触顶 |

## 3. 申万历史行业成员多截面还原实测

**结论：部分可用（CONDITIONAL）。** `sw_daily` 完整可用；但历史**退出成分**无法获取，截面还原只能按 `in_date` 单端过滤，得到的是**上界**而非精确历史成员。

分类口径：SW2021.L1=31；SW2021.L2=134；SW2021.L3=346；SW2014.L1=28

| 截面日期 | 还原成分股数（唯一） | 成员行数 | 覆盖一级行业 | 覆盖三级行业 |
| --- | --- | --- | --- | --- |
| 2019-06-30 | 2805 | 2805 | 31 | 297 |
| 2022-06-30 | 4464 | 4464 | 31 | 335 |
| 2026-11-24 | 5919 | 5919 | 31 | 337 |

| 指标 | 实测值 |
| --- | --- |
| index_member_all 总行数 | 5919 |
| in_date 覆盖率 | 100.0% |
| out_date 覆盖率 | 0.0% |
| is_new='Y' 行数 | 5919 |
| 最早 in_date | 1989-11-01 |
| 历史深度 | 37.1 年 |
| 当期还原 vs is_new 一致性 | 是 |
| 还原方法 | 仅按 in_date 过滤（out_date 全空 => 历史截面为上界，可能多算已退出成分） |
| sw_daily 状态 | ok（3134 行，含 pe/pb/float_mv=True，2014-01-02 起） |
| index_weight（申万） | status=ok, rows=0 |
| index_weight（沪深300 对照） | status=ok, rows=300，命中日期 20260930 |

**为什么是上界：** `index_member_all` 5919 行中 `out_date` 全为空、`is_new` 全为 `Y`；`index_member(is_new='N')` 返回 0 行。也就是说 5000 积分权限下只拿得到「现存成分」，2019/2022 截面的成分股若已调出行业，会被错误地计入。做板块广度与轮动研究时必须显式标注该偏差，或改用可精确到日的替代成分源（见第 9 节）。

## 4. ETF 行情、份额、净值、持仓与跟踪指数覆盖

**结论：主链路可用。** 场内基金 3043 只（状态 L 的 2293 只），跟踪基准字段 `benchmark` 覆盖 100.0%。

| 接口 | 状态 | 行数 | 最早 | 最新 | 说明 |
| --- | --- | --- | --- | --- | --- |
| fund_basic(market=E) | ok | 3043 | - | - | 含 benchmark/管理费/托管费/上市日期 |
| fund_daily | ok | 2212 | 2012-05-28 | 2026-11-24 | 单日有行情 2212 只 / L 状态 2293 只 = 96.5% |
| fund_nav | ok | 3538 | 2012-05-28 | 2026-11-24 | unit_nav/accum_nav/adj_nav/net_asset 齐全 |
| fund_share | ok | 3000 | 2014-08-07 | 2026-11-24 | 份额自 2014-08-07 起（早期缺失） |
| fund_adj | ok | 2600 | 2016-03-14 | 2026-11-24 | 复权因子自 2016-03-14 起 |
| fund_portfolio | ok | 339 | 2026-06-30 | 2026-06-30 | 当季不足 50 行自动回退上一季；ann_date=有 |

## 5. 财务数据 `ann_date` / `f_ann_date` 覆盖率与 PIT 可行性

**结论：支持 Point-in-Time。** 抽样 6 只股票、280 条利润表记录，`ann_date` 覆盖 100.0%、`f_ann_date` 覆盖 100.0%，`f_ann_date < ann_date` 的反常记录 0 条。

| 证据项 | 实测值 |
| --- | --- |
| 抽样区间 | 2016-12-31 ~ 2026-09-30 |
| ann_date 覆盖率 | 100.0% |
| f_ann_date 覆盖率 | 100.0% |
| 公告滞后（会计期末→实际公告）中位数 | 34.5 天 |
| 公告滞后 P90 | 93.1 天 |
| 公告滞后 最大/最小 | 1033 / 15 天 |
| 负滞后（公告早于期末，逻辑异常） | 0 |
| report_type 分布 | type1=280 |
| 按 ann_date 直接取数（PIT 原语） | ann_date=2026-04-30 时点返回 2169 行 / 1265 只股票 |
| PIT 判定 | 通过 |

回测取数必须使用 `f_ann_date <= 交易日` 的过滤口径（而非 `end_date`），否则会产生前视偏差；本阶段已实测 `income_vip(ann_date=...)` 可按时点直接取数，是 P1 增量落地的可行原语。

## 6. 估值与市值数据（`daily_basic`）历史覆盖

**结论：充足。** 全市场单日 5576 行；单只股票（000001.SZ）分段拉取后 9452 行，最早至 `1991-04-04`，字段 18 个，pe/pe_ttm/pb/ps/total_mv/circ_mv/turnover_rate 全在。

| 项目 | 值 |
| --- | --- |
| 全市场单日行数 | 5576 |
| 单只股票历史行数（分段合并） | 9452 |
| 最早日期 | 1991-04-04 |
| 字段数 | 18 |
| 估值字段 | ts_code, trade_date, close, turnover_rate, turnover_rate_f, volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, dv_ratio, dv_ttm, total_share |
| 复权因子历史 | 8702 行，1991-04-03 起 |

## 7. 东方财富新闻温和采集原型实测

**结论：通过，未触发限流/熔断。**

| 指标 | 实测值 |
| --- | --- |
| 请求次数 / 成功 | 2 / 2 |
| 总耗时 | 5.03 s |
| 相邻请求间隔（实测） | 4.88s |
| 解析条数 / 入库新增 | 60 / 0 |
| 重复条数（三把锁） | 60（{'duplicate_news_id': 60}） |
| 重复拉取第 1 页的去重率 | 100.0%（重拉 30 条，重复 30 条） |
| 字段完整度 | title=100.0%；source_url=100.0%；published_at=100.0%；summary=100.0%；content_hash=100.0%；fetched_at=100.0% |
| 熔断状态 | closed（连续失败 0 次） |
| 是否触发限流 | 否 |
| 每日请求预算 | 8 / 10（当日剩余） |
| 限流策略 | 串行并发=1；同域名随机间隔 3~5s；无代理轮换；403/429/验证码即熔断 |
| 入库总量 | 60 |

**历次采集运行（来自 `ingestion_runs`）：**

| 开始时间 | 请求数 | 写入行数 | 失败数 | 熔断状态 |
| --- | --- | --- | --- | --- |
| 2026-11-25T05:25:41Z | 2 | 0 | 0 | closed |
| 2026-11-25T05:10:53Z | 2 | 60 | 0 | closed |

> 本次为**增量重复运行**：解析到的条目全部命中已有记录（`duplicate_news_id`），说明增量去重生效，未产生重复数据。

## 8. 新闻能否通过股票代码/名称词典关联到公司与板块？

**结论：可以，但覆盖有限（17/60 = 28.3%）。** 词典由 `instrument_master` 名称构建（8970 条，长度≥3 才收录），优先代码精确匹配、其次名称命中，避免两字泛词误判。

| 新闻标题（截断） | 命中个股 | 命中板块 | 命中主题 |
| --- | --- | --- | --- |
| 年内大牛股三连板！投资者调侃：3nm制程豆浆GPU？ | 九阳股份 | - | - |
| 中美贸易理事会项下农业工作组首次会议在京举行 | 农产品 | - | - |
| 政策暖风频吹！中药板块底部价值显现 多股获融资客逆势加仓(名单) | 上海医药、新华医疗、西藏药业、莱美药业、以岭药业、重药控股 | - | - |
| 全国进入流感流行季！机构紧盯多只概念股 这6股获超百家调研(名单) | 可孚医疗、九安医疗、丽珠集团、英诺特、诺唯赞、新产业 | - | - |
| 机器人概念股连续涨停！柯力传感、长华集团提示风险 | 柯力传感、长华集团、机器人 | - | - |

局限：列表页只有标题与摘要，缺少正文与公告原文，实体链接召回率偏低属预期；P3 接入正文抽取 + 产业链图谱后再评估真实召回率。**P0 不做任何情绪打分或事件推断。**

## 9. 数据缺口与可行替代方案

| 严重度 | 缺口 | 实测说明 | 替代方案 |
| --- | --- | --- | --- |
| medium | 退市日期字段 | stock_basic 不返回 delist_date（字段仅 ts_code/symbol/name/area/industry/cnspell/market/list_date/act_name/act_ent_type），退市股的 valid_to 只能记 unknown | 用 daily 该股最后一条 trade_date 推断退市日；或用 namechange + 交易所公告核对 |
| medium | ST 股票名单接口（stk_st） | 接口不可用：请指定正确的接口名（Tushare 无该接口名） | 用 stock_basic.name 含 'ST'/'*ST' 前缀 + namechange 事件流重建 ST 区间 |
| low | ETF 份额历史起点 | fund_share 最早仅到 2014-08-07（510300.SH 成立于 2012-05-28） | 2012~2014 年的 ETF 规模/份额变化改用 fund_nav 的 net_asset 字段近似，并标注口径差异 |
| low | ETF 复权因子历史起点 | fund_adj 最早仅到 2016-03-14，分红再投资口径的长期收益需注意 | 早期区间用 fund_nav 的 adj_nav（复权净值）替代 |
| high | 申万历史退出成分（out_date） | index_member_all 返回 5919 行，out_date 全为空、is_new 全为 Y；index_member(is_new='N') 亦返回 0 行 —— 5000 积分下拿不到已退出成分 | ① 用 index_weight 按历史日期还原中证/国证行业指数成分（可精确到日）；② 申万官网成分调整公告 + 公告源适配器补录；③ 成分还原失败时，板块内广度研究改用「当期成分 + in_date 约束」并显式标注上界偏差 |
| medium | 申万成分权重 index_weight | index_weight 对申万指数返回 0 行（对 000300.SH 正常返回） | 用等权或自由流通市值近似权重；或改用中证行业指数（有官方权重） |

## 10. 进入 P1 前还需完成的准备

- **申万历史成分**：优先验证 `index_weight` 对中证/国证行业指数按历史日还原成分的可行性；若可行，P1 用「官方指数权重」替代申万成分做历史广度，申万只用于当期分类。
- **ST 与退市状态**：用 `namechange` + `daily` 最后交易日重建 ST 区间与 `valid_to`，补齐 `instrument_history` 事件流。
- **ETF 份额/复权的早期缺口**：fund_share 2014-08 起、fund_adj 2016-03 起，2013 年前的 ETF 折溢价与规模研究需显式标注不可用区间。
- **新闻正文与官方公告**：P0 只验证列表页；P1 末需把巨潮/交易所适配器接入（`announcement_adapters.py` 已留契约），媒体稿必须能回溯到原始公告。
- **增量调度与幂等**：把 `audit_tushare.py` 的拉取逻辑沉淀为「按日增量 + 交易日历驱动 + 断点续跑」，并复用 `ingestion_runs` 做监控。
- **数据质量校验**：为 Layer 2 增加行数/主键/时间单调性断言（如 `trade_date` 不重复、`f_ann_date >= end_date`）。
- **Token 与密钥管理**：`.env` 已排除入库，P1 上线前改为环境变量注入或密钥管理服务。

> 本阶段到此停止：未开发任何 Opportunity Score、权重公式、选股/选 ETF 逻辑或前端业务页面。

## 附录 A：复现命令

```bash
python scripts/init_db.py            # 建表
pytest tests/ -v                     # 单元测试
python scripts/audit_tushare.py      # Tushare 全量审计（约 60 次调用）
python scripts/audit_news.py         # 东财温和采集验证（<=3 次请求）
python scripts/build_p0_report.py    # 生成本报告
uvicorn main:app --app-dir backend   # GET /health
```

## 附录 B：本次运行环境

| 项目 | 值 |
| --- | --- |
| 审计开始/结束 | 2026-11-25T05:27:19Z → 2026-11-25T05:27:29Z |
| Tushare 调用次数 / 耗时 | 63 次 / 9.89 s |
| Token 长度（不回显内容） | 56 |
| 积分档位 | 5000 |
| 数据发布日 / 日历最近交易日 | 2026-11-24 / 2026-11-25 |
| 样本落盘目录 | data/raw/tushare_sample/、data/raw/news_sample/ |
| 元数据库 | data/meta.db（news=60 条） |
