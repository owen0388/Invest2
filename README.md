# Invest 2.0 — 数据底座与板块研究层

A 股行业/主题机会发现系统的**数据底座与板块研究层**。

| 阶段 | 状态 | 内容 |
| :--- | :--- | :--- |
| P0 | 已完成并验收 | 工程骨架、统一身份、真实数据源审计、温和采集原型 |
| P1 | 已完成并验收 | 24 个数据集 / 4,876 万行历史落地、增量同步、质量门禁 |
| P2 | 已完成并验收 | 板块趋势 / 板块广度（双口径）/ 板块催化线索（Layer 3） |
| P3 | 已完成并验收 | 信号有效性统计层（Layer 4）：14 信号 × 51 板块的历史超额分布、子区间稳定性、双口径差值监控 |
| P4 | 已完成并验收 | 复合信号与回测验证层（Layer 5）：pooled 准入、连续因子正交化、三轨回测、板块→ETF as-of 映射 |
| P5 | 已完成并验收 | 因子有效性诊断与新维度扩展：A/W 样本外验证（OOS + walk-forward）、估值/拥挤度/资金维度、诊断矩阵、第二版复合对照 |
| P6 | 已完成并验收 | 基本面景气维度扩展与换手结构诊断：PIT 财务聚合、Wilson 升级门禁、低频/缓冲区对照、V3 复合 |
| P7 | 已完成并验收 | 执行层研究：板块内个股角色画像、板指/ETF/个股三载体对比、双层归因、A 股执行约束与分段成本 |
| P8 | 已完成并验收 | 观察看板与全品种三维状态排行榜：只读 FastAPI + DuckDB 视图、影子运行账本、Vue3 前端五模块 |
| **P8.5** | **进行中** | 每日机会与风险驾驶舱：行业风格分类、透明 5+4 条件度、五状态区、状态区影子账本（20/60 日收益自动回填） |

**不含个股评分、预测模型、实盘下单逻辑与投资建议。**
P4 的板块轮动回测是「方法论是否成立」的验证；P5 诊断出「纯价格/估值机械周频轮动不成立」；
P6 在此基础上补基本面景气维度，并诊断换手结构；P7 确认个股载体跑不赢板指/ETF。
P8 首次开放展示层，但它是**只读观察工具**——没有评分、没有推荐、没有下单，
所有接口只做 SELECT，唯一的写入是调度脚本追加的影子账本。

> **OOS 状态**：`2024-07-01 ~ 2026-11-24` 已在 P5 被看过，正式标记为 **BURNED_OOS（已烧毁）**，
> 不得再作为任何新版本的干净样本外。P6/P7 的主证据都是 IS 段（2020-01-02 ~ 2024-06-30）。

> **事件口径**：P7 起统一以 P6 的「逐日横截面分位事件」为准，P3 的 0/1 状态事件仅存档。

> **驾驶舱口径（P8.5）**：机会度 = 5 条机会条件通过数 × 20%，风险度 = 4 条红牌触发数 × 25%，
> 五区按固定优先级互斥；阈值预注册在 `backend/app/p8/cockpit.py::THRESHOLDS`，不为任何板块调整。
> 状态区的真实胜率由 `p8_zone_shadow_log` 自 **2026-11-25** 起累积，样本 < 20 只报进度、不报胜率。
>
> **价格口径（P7 锁定，P8 起含角色特征）**：个股收益与角色特征（ret20/dd20）用
> `stock_daily.close × stock_adj_factor`（等价 `stock_daily_bwd`），涨跌停/停牌判定用**未复权** `close`，
> ETF 用 `etf_daily.close × etf_adj_factor`（全收益），板指与 `000300.SH` 为**价格指数（不含分红）**，
> 前端展示价用动态前复权 `v_close_fwd`。个股/ETF 的超额因此含约 1.58pp/年 的分红顺风，
> 结论方向保守，详见 `docs/P7_ACCEPTANCE_REPORT.md` 第 9 节。
>
> 角色特征原为未复权，已于 2026-11-26 统一为复权（回看窗与阈值零改动），
> 重算前后对照见 `docs/P7_ROLE_CALIBER_RERUN.md`——只有 leader 组变化，core/elastic 一字未动。

- 长期蓝图：`docs/MASTER_PLAN_V1.1.md`
- P0 设计说明：`docs/P0_DESIGN.md`
- P0 审计报告（真实数据自动生成）：`docs/P0_AUDIT_REPORT.md`
- P3 设计说明：`docs/P3_DESIGN.md`
- P3 验收报告（真实数据自动生成）：`docs/P3_ACCEPTANCE_REPORT.md`
- P4 设计说明：`docs/P4_DESIGN.md`
- P4 验收报告（真实数据自动生成）：`docs/P4_ACCEPTANCE_REPORT.md`
- P5 设计说明：`docs/P5_DESIGN.md`
- P5 验收报告（真实数据自动生成）：`docs/P5_ACCEPTANCE_REPORT.md`
- P6 设计说明：`docs/P6_DESIGN.md`
- P6 验收报告（真实数据自动生成）：`docs/P6_ACCEPTANCE_REPORT.md`
- P7 设计说明：`docs/P7_DESIGN.md`
- P7 验收报告（真实数据自动生成）：`docs/P7_ACCEPTANCE_REPORT.md`
- P8 设计说明：`docs/P8_DESIGN.md`
- P8 验收报告（真实数据自动生成）：`docs/P8_ACCEPTANCE_REPORT.md`
- P8.5 设计说明：`docs/P8.5_DESIGN.md`（5+4 规则与阈值预注册）
- P8.5 验收报告（真实数据自动生成）：`docs/P8.5_ACCEPTANCE_REPORT.md`

**看板启动（P8）**

```bat
:: Windows 一键：构建前端（首次）+ 启动 API + 打开浏览器
start_dashboard.bat
```

### 每天收盘后怎么更新

```bat
:: 1) 先看要不要刷（只读，返回码 0=新鲜 1=落后）
python scripts/check_fresh.py

:: 2) 一键补齐缺失交易日（幂等，已新鲜就空转）
python scripts/refresh_now.py
```

注册成 Windows 计划任务（周一至周五 16:30 与 19:30，后者兜底；机器没开会补跑）：

```powershell
.\scripts\setup_schedule.ps1 -DryRun      # 先看会做什么
.\scripts\setup_schedule.ps1              # 注册
.\scripts\setup_schedule.ps1 -Unregister  # 卸载
```

日志在 `data/findings/refresh_YYYYMMDD.log`。

> 收盘后 `sw_daily` 常要等几小时才发布。这期间 `check_fresh.py` 会报「上游未发全，
> 等发布后再跑」，展示层锚点自动回退到上一个完整交易日——不会把残缺日当成今天。
> 16:30 与 19:30 两个触发点就是为这件事准备的：16:30 经常只拿到个股，19:30 才补上行业指数。

### 部署到远程服务器

见 `deploy/README.md`。要点：**不需要把 6.3 GB 全搬上去**——看板只读
`data/research` + `data/findings` + `data/normalized/index_daily`，合计约 **122 MB**；
日常只同步近 N 天变更的文件，几十 MB 一次，替换后无需重启服务。

```powershell
.\deploy\sync_to_server.ps1 -Target user@host -Full   # 首次
.\deploy\sync_to_server.ps1 -Target user@host         # 日常增量
```

也可以分步：`python scripts/build_p8_snapshot.py` 生成展示快照 →
`cd frontend && npm install && npm run build` → `python scripts/run_dashboard.py`，
访问 `http://127.0.0.1:8000/app`，接口文档在 `/docs`。

### 本地浏览器逐页检查清单

打开 `http://127.0.0.1:8000/app` 后按下表逐页核对。任何一项不符，先看
`/api/meta/status` 的 `reasons`，再看控制台报错。

| # | 页面 | 必看项 | 预期 |
| --- | --- | --- | --- |
| 0f | 全局顶栏 | 锚点日期 | 必须是**数据完整**的交易日（板块数 ≥170）；若当天上游未发全，锚点应自动回退到前一完整日，而不是显示一个只有十几个板块的残缺日 |
| 0a | **驾驶舱首页** | 六个状态区计数胶囊 | 右侧机会 / 左侧击球 / 风险预警 / 临界观察 / 趋势持有 / 常态观望 均有数字，且合计 = 顶部「当前 N 个板块」 |
| 0b | **驾驶舱首页** | 机会度 / 风险度进度条 | 两个数字必须能被 5+4 灯牌解释（在详情页可逐条核对）；不出现「综合评分」之类黑盒分 |
| 0c | **驾驶舱首页** | 默认口径 | 默认展示申万二级（`sw_upper_bound` / L2，124 个），可切中证一级与申万一级；切换后卡片整体替换、不混排 |
| 0d | **驾驶舱首页** | 「仅看有可执行 ETF」开关 | 打开后只剩有映射 ETF 的板块（当前 31 个），其余不再出现；无 ETF 的卡片显示灰色「不可执行 · 按现金」 |
| 0e | **驾驶舱首页** | 三行直白提示 | 每张卡片都有「已达标 / 差什么 / 等什么」，且带具体数字（分位、pp、%）；「等什么」不出现具体买卖点位 |
| 0 | 全局顶栏 | 数据锚点 / 市场状态 / 双口径差值 / 样本标签 | 四枚状态芯片都有值；锚点日期与最新行情日一致；若过期应出现红色告警条并列出表名 |
| 0 | 全局顶栏 | 免责横幅 | 顶部黄条常驻「不构成任何投资建议」，任何页面滚动都不消失 |
| 1 | 板块雷达 | 四区间计数与列表 | Top2 进场区/持仓区/Top5 出场区/观望；进场区板块排名必须是 1–2 且不在持仓里 |
| 1 | 板块雷达 | 不可执行板块 | 显示为灰色胶囊「不可执行 · 现金 100%」，不得显示 ETF 代码 |
| 1 | 板块雷达 | 状态标签 | 锚点在 2024-07-01 之后，右上角必须显示 `BURNED_OOS` |
| 2 | 板块全榜 | 切换口径/层级 | 切到 `sw_upper_bound` 后列表整体替换，不出现两种口径混排 |
| 2 | 板块全榜 | 表头说明 | 0–100 列旁有「?」，悬停提示「状态分位（0–100）」 |
| 2 | 板块全榜 | 点行 | 进入该板块详情页，标题与所点板块一致 |
| 3 | ETF 全榜 | 列名 | 有「对板指偏离」，**没有**「跟踪误差」；该列悬停说明含成分差异与折溢价 |
| 3 | ETF 全榜 | 折溢价 > 3% 的行 | 数值标红（预警），不隐藏 |
| 4 | 个股全榜 | 角色/排雷列 | leader 行标红；excluded 行的「排雷」列必须给出具体原因（ST/预亏/扣非…） |
| 4 | 个股全榜 | 展示价 | 「展示价」列与行情软件现价一致（前复权且锚点最新）；不应高于真实收盘 |
| 5 | 板块详情 | 曲线与表格 | 趋势图有收盘/MA20/MA60 三条线；广度图有两条线；ETF/角色表非空（无 ETF 时给出明确空文案） |
| 5a | 板块详情 | 驾驶舱灯牌 | 顶部「5 项机会条件 + 4 项风险红牌」齐全；点击的板块与状态区色标一致 |
| 5 | 板块详情 | 在池轨迹 | 52 格时间线，实心格对应在池期；2024-07-01 之后仍显示，但带 `BURNED_OOS` 提示 |
| 6 | 影子账本 | 冻结记录 | 有当日记录（若调度已跑）；`SHADOW_LIVE` 标签可见；无记录时显示「尚未产生冻结记录」而非空白 |
| 6 | 影子账本 | 风险汇总 | 三个面板都有数据或明确空态，不得出现前端报错 |
| 7 | 口径与声明 | 六行价格表 | 含「角色特征（ret20/dd20）」为复权、「涨跌停判定」为未复权、含 `v_close_fwd` |
| 7 | 口径与声明 | 基准声明原文 | 与接口 `BENCHMARK_DISCLAIMER` 一字不差 |
| 7 | 口径与声明 | 负面清单 | 列出被禁止的字段名，且页面别处不出现「综合评分/建议买入」等字样 |

命令行快速自检（不打开浏览器也能验证接口）：

```bash
curl -s http://127.0.0.1:8000/api/meta/status | python -m json.tool | head -30
curl -s "http://127.0.0.1:8000/api/rankings/boards?limit=3" | python -m json.tool | head -20
```

---

## 1. 快速开始

```bash
# 1) 安装依赖（Python 3.11+）
pip install -r requirements.txt

# 2) 配置密钥
cp .env.example .env
#   编辑 .env，填入 TUSHARE_TOKEN=<你的 5000 积分 Token>

# 3) 初始化元数据库（幂等）
python scripts/init_db.py

# 4) 单元测试
pytest tests/ -v

# 5) 真实接口审计（约 60 次 Tushare 调用，10~30 秒）
python scripts/audit_tushare.py

# 6) 东方财富新闻温和采集验证（<= 3 次请求，约 15 秒）
python scripts/audit_news.py

# 7) 生成审计报告
python scripts/build_p0_report.py

# 8) 起服务（只有一个健康检查）
uvicorn main:app --app-dir backend --port 8000
curl http://127.0.0.1:8000/health
```

> Windows 提示：如系统装有多套 Python，请用项目指定的解释器执行（例如
> `F:\Python312\python.exe -m pytest tests/`）。若本机存在失效代理环境变量
> （`http_proxy=http://127.0.0.1:xxxx` 指向的端口无响应），保持 `.env` 中
> `HTTP_TRUST_ENV=false`，程序会直连而不走系统代理。

---

## 2. 目录结构

```text
backend/app/core        配置 / 日志 / 时间规范 / 统一身份
backend/app/db          SQLite 元数据模型、Parquet+DuckDB 数据湖、仓储层
backend/app/providers   Tushare 客户端、东方财富新闻采集、实体链接、官方源适配器契约
backend/app/schemas     Pydantic v2 数据契约
backend/main.py         FastAPI，仅 /health
data/raw                Layer 1 原始落盘（Tushare 样本、新闻原始页、同步运行清单）
data/normalized         Layer 2 标准化层（24 个数据集，按年分区 Parquet）
data/research           Layer 3 研究层（板块趋势 / 广度 / 成员版本 / 双口径差值）
data/findings           Layer 4-5 结论层（信号统计 / 复合信号 / 回测 / ETF 映射）
data/meta.db            SQLite 元数据库
scripts                 建表 / 审计 / 报告生成
tests                   单元测试
docs                    设计说明、审计报告、总纲存档
```

---

## 3. 数据源与边界

| 数据源 | 用途 | 约束 |
| :--- | :--- | :--- |
| Tushare Pro（5000 积分） | 行情、ETF、申万行业、财务、估值、期货 | **主结构化数据源**；禁止调用额外付费的 `news` / `anns_d` |
| 东方财富公开新闻列表 | 新闻线索 | **非行情源**；串行、间隔 3~5 秒、每日上限 10 次、遇 403/429/验证码立即熔断，禁止代理轮换 |
| 巨潮 / 交易所 / 部委 | 公告与政策（尚未接入） | 只定义适配器契约，不抓取 |

---

## 4. P0 验收项（已归档）

| 验收项 | 命令 | 状态 |
| :--- | :--- | :--- |
| 建表成功 | `python scripts/init_db.py` | 通过（6 张表） |
| 单元测试全过 | `pytest tests/` | 通过（见终端输出） |
| Tushare 审计落盘 | `python scripts/audit_tushare.py` | 通过（`data/raw/tushare_audit_result.json` + 样本 Parquet） |
| 新闻采集原型 | `python scripts/audit_news.py` | 通过（`data/raw/news_audit_result.json`） |
| 报告自动生成 | `python scripts/build_p0_report.py` | 通过（`docs/P0_AUDIT_REPORT.md`） |

---

## 5. 关键约定（改代码前必读）

1. **身份不可变**：`instrument_id` 形如 `stock:SSE:600000`，一经生成不改写；改名/退市走
   `instrument_history`，多源代码走 `instrument_provider_mapping`。
2. **时间必须可追溯**：所有落盘数据带 `source` + `fetched_at`；财务保留 `ann_date`/`f_ann_date`；
   行业成分保留 `in_date`/`out_date`；未知时间写 `unknown`，**禁止用当天日期兜底**。
3. **SQLite 只放元数据**：行情/财务/成分等时序数据一律 Parquet + DuckDB。
4. **审计结论不得手写**：`docs/P0_AUDIT_REPORT.md` 由脚本根据 JSON 生成，改口径就改脚本重跑。
5. **不越界**：不写个股评分模型、不写推荐、不做前端页面、不部署常驻服务（P4 起允许
   `composite / composite_pct / selected / target_weight` 这类**统计排序与回测审计字段**，
   但仍禁止 `score / recommendation / buy / sell / rating / target_price`）。

---

## 6. 已知环境限制

* 部分 Windows 环境的 `socket.socketpair()` 被系统策略拦截，会导致任何 asyncio 应用
  （Starlette TestClient、uvicorn）在创建事件循环时阻塞。此时 `pytest` 中 HTTP 级用例会自动
  跳过（`2 skipped`），单元级 `/health` 验证仍然执行；换到正常环境会自动跑完整 HTTP 链路。
* `daily` 单次返回上限 6000 行、`fut_daily` 2000 行，取长历史必须分段（脚本已内置）。

---

## 7. 阶段推进规则

每一阶段完成后**立即停止**，等人工审核后再进入下一阶段；任何阶段都不得自动进入下一阶段。
当前进度见顶部表格，P1~P4 的细节分别见第 8、9、10 节与 `docs/P*_*.md`。

---

## 8. P1 阶段（数据底座落地）

P1 在 P0 基础上完成「历史全量落地 + 增量同步 + 质量门禁」，研究区间自 **2020-01-01** 起，
行情预热自 **2019-06-01**、财务预热自 **2018-01-01**（更早的数据一律不取）。

### 8.1 常用命令

```bash
# 参考数据（必须先跑：日历/身份/分类是其它数据集的前置）
python scripts/sync_history.py --dataset trade_cal,stock_basic,sw_classify,sw_member_raw

# 全量回补（可反复执行，已完成的交易日会自动跳过；中断后直接重跑即可续传）
python scripts/sync_history.py --dataset stock_daily --rate-limit 480 --workers 8

# 断点续跑：先反查「状态=ok 但数据缺失」的键并重置，再补齐
python scripts/sync_history.py --dataset stock_daily --repair

# 单日重跑（幂等验证）
python scripts/sync_history.py --dataset stock_daily --date 2024-06-03 --force

# 查看同步进度
python scripts/sync_history.py --status

# 参考数据加工：ST 区间 / 退市日 / 申万成分快照 / 历史成分近似还原
python scripts/build_reference.py

# 生成 P1 验收报告
python scripts/build_p1_report.py
```

### 8.2 数据集与落盘位置

标准化数据：`data/normalized/<dataset>/year=YYYY/data.parquet`（按年分区，主键去重）
原始数据：`data/raw/<dataset>/year=YYYY/part-<key>.parquet`（按抓取键分片，保留供应商原样字段）

| 分组 | 数据集 |
| :--- | :--- |
| 参考 | `trade_cal`、`stock_basic`、`sw_classify`、`sw_member_raw` |
| 股票 | `stock_daily`、`stock_adj_factor`、`stock_daily_basic`、`stock_limit`、`stock_suspend`、`stock_namechange` |
| ETF | `etf_daily`、`etf_nav`、`etf_share`、`etf_adj_factor`、`etf_portfolio` |
| 申万 | `sw_daily`、`csi_industry_weight`（中证行业历史权重，精确广度用） |
| 财务 | `fin_income`、`fin_balancesheet`、`fin_cashflow`、`fin_indicator`、`fin_forecast`、`fin_express`、`fin_mainbz` |

### 8.3 两条必须知道的工程约定

1. **先落盘、后标记**：`sync_state` 只在数据写入成功后标记 ok。写入是批量缓冲的，
   若提前标记，进程被中断就会留下「状态成功但数据缺失」的永久空洞。
2. **`--repair` 是状态的唯一可信来源校验**：它用「数据里到底有没有这一天」反查状态，
   而不是相信状态表。中断后建议先 `--repair` 再续跑。

---

## 9. P3 阶段（板块信号有效性统计层）

P3 在 Layer 3（板块趋势 / 广度）之上加一层 **Layer 4 = `data/findings/`**：把「信号条件 →
未来 5/10/20/60 日超额收益分布」做成可重建的统计事实表。**不是策略、不是推荐、不是评分**。

### 9.1 常用命令

```bash
# Layer 4 全量重算（落盘 data/findings/）
python scripts/refresh_findings.py

# 幂等校验：连跑两次比对内容指纹
python scripts/refresh_findings.py --check-idempotent

# Layer 3 刷新 + 幂等校验（45 日窗口）
python scripts/refresh_layer3.py --check-idempotent

# 生成 P3 验收报告
python scripts/build_p3_report.py

# 注册 Windows 计划任务（周一~周五 15:30 日更 / 周六 09:00 刷 Layer 4）
# 见 scripts/register_daily_task.ps1，按注释里的命令行执行
```

### 9.2 P3 的三条硬口径

1. **分位 `min_periods=60`**：`rolling(250, min_periods=60).rank(pct=True)`，前 250 日呈扩张窗口。
   写成 `min_periods=250` 会让 2020 年整年没有分位信号。
2. **样本以 `events` 为准**：信号由 `False→True` 的首日才算一个事件，连续驻留日不算。
   `active_days / events` 实测可达 24.9 倍，按 active_days 统计会把样本量虚增一个量级。
3. **尾部一律 NaN**：窗口不满的未来收益直接剔除，禁止用局部收益冒充 60 日收益。

### 9.3 产出

| 位置 | 内容 |
| :--- | :--- |
| `data/findings/signal_stats/` | 52,752 行：14 信号 × 51 板块 × 2 基准 × 4 窗口 × 3 区间 × 5 种样本口径 |
| `data/findings/signal_stability/` | 5,712 行：2020-2022 与 2023-2026 两段胜率差 |
| `data/findings/signal_correlation/` | 210 行：14 信号两两相关（phi） |
| `data/research/caliber_diff/` | 1,670 行：双口径 `up_ratio` 日均值差与告警标记 |
