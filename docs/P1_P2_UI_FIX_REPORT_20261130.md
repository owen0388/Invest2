# P0 尾项收口、P1/P2 修复与线上界面优化报告

- 执行日期：2026-11-30
- 上游基线：`docs/P0_FIX_REPORT_20261130.md`
- 线上地址：https://invest.mengrengjiu.com/app/
- 验证结果：
  - 后端测试：全量 **529 项全过**（含新增 `tests/test_p1_fixes.py` 10 项、`tests/test_p2_fixes.py` 7 项，以及补强的 `tests/test_p0_fixes.py` 15 项）；
  - 前端校验：`tsc --noEmit` 零报错、`npm run check` 全部 11 个模板编译与作用域绑定通过、`vite build` 生产构建成功（ECharts Core 按需分包）；
  - 线上巡检：`invest2-api` 重启生效，全页面 0 JS 报错、0 失败网络请求，`/health` 与 `/api/meta/status` 正常返回锚点 `2026-11-27` 与 `LIVE 前瞻`。

---

## 1. P0 验收尾项收口（3 处）

| 编号 | 问题 | 修复方案 | 主要文件 |
| --- | --- | --- | --- |
| P0-3.1 回归 | 多版本财报表直接 `shift(1)` 会把同报告期更正公告当成「上一季」，缺期时跨多季相减 | 新增 `_prev_quarter_end()` 按日历确定性推算上一季度末，再走 `merge_asof(..., direction="backward")` | `backend/app/research/fundamental.py` |
| P0-3.5 语义 | `exec_lag=1` 在周/月调仓序列 `rb` 上回退，实际滞后 1 周 / 1 月而非 1 个交易日 | 改为基于 `ctx.dates` 交易日历回退 `pos - lag`（严格 `T-1` 交易日） | `backend/app/research/backtest.py` |
| P0-5.2 遗漏 | `/api/radar`、详情页 `v_stock_rank` 与个股榜 `caliber` 子查询漏加 `max(trade_date)` 锚点 | 统一补齐 `trade_date = (SELECT max(trade_date) FROM ...)`，跨年双分区不翻倍 | `backend/app/p8/api.py` |

---

## 2. P1 策略优化与性能瓶颈修复（P1-1 ~ P1-5）

| 编号 | 修复内容 | 主要文件 |
| --- | --- | --- |
| **P1-1** W-buffer 与驾驶舱 | 1. 新增 `refresh_w_buffer_only()`（不跑 1000 次随机对照，仅增量更新 `W-buffer` 持仓明细），接入 `schedule_daily.py` 的 `composite_only` 日更链路；<br>2. 新增 `pool_cutoffs(pool_size)`（小池 `<=15` 保持 Top2/Top5，大池按 20%/50% 比例缩放）；<br>3. `/api/radar` 新增 `caliber` / `level` 隔离参数；<br>4. 驾驶舱 `_expanding_pct` 统一为 250 日滚动窗，`evaluate(..., prev_state=...)` 支持 `HYSTERESIS` 滞回防抖。 | `backend/app/research/turnover_diag.py`<br>`scripts/schedule_daily.py`<br>`backend/app/p8/rules.py`<br>`backend/app/p8/api.py`<br>`backend/app/p8/cockpit.py` |
| **P1-2** 复合因子与门禁 | 1. 新增 `_winsorize_mad()` 窄截面去极值，支持 `tolerate_missing` / `min_valid_factors`（有效因子数 `>= ceil(K/2)` 即保留并中性填 `0.5`，记录 `valid_factors`，默认保持 P4 锁定基线兼容）；<br>2. `compute_p6_diagnostics` 新增 `caliber` / `level` 单池隔离与 `use_monthly_wilson` 非重叠月频门禁开关。 | `backend/app/research/composite.py`<br>`backend/app/research/composite_v2.py`<br>`backend/app/research/p6_diag.py` |
| **P1-3** 云端内存与查询 | 1. `views.py` 基于目录 `(path, size, mtime_ns)` 指纹缓存进程级只读 DuckDB 连接，强制 `SET memory_limit = '192MB'; SET threads TO 2;`；<br>2. 重写 `records(df)` 按列转换并清洗 `NaN/Inf/NaT`，消除整表 `astype(object)` 内存翻倍；<br>3. `/api/cockpit` 筛选条件与 `max(trade_date)` 下推到 SQL；`/api/cockpit/stats` 优先直读预计算 `p8_zone_shadow_stats.json`；`/api/meta/status` 消除重复表扫描。 | `backend/app/p8/views.py`<br>`backend/app/p8/api.py` |
| **P1-4** 本地增量与同步安全 | 1. `SyncContext` 透传 `start_date` / `end_date`，`sw_daily` 与 `index_daily` 日更仅拉取当日增量，不再每日重拉 2019 至今全历史；<br>2. `refresh_now.py` 增加 `data/.refresh.lock` 锁文件；`sync_to_server.ps1` 同步前检锁、排除 `*.tmp`/`*.log`、远端用 `trap` 自动清理暂存，并对 4 张单日快照表启用 `rsync --delete` 清理跨年旧分区。 | `backend/app/sync/datasets.py`<br>`backend/app/sync/engine.py`<br>`scripts/refresh_now.py`<br>`deploy/sync_to_server.ps1` |
| **P1-5** Vue 3 驾驶舱 | 1. 安装 `echarts` 并移除 `vite.config.ts` 的 `external: ["echarts"]`；`LineChart.ts` 改为动态按需引入 `echarts/core`，挂载容器改 `v-show` 解除 `v-if` 死锁，绑定 `ResizeObserver`；<br>2. `api.ts` 支持 `AbortSignal` 防竞态；`Shadow.ts` / `Stocks.ts` 改 `Promise.all` 并行；<br>3. `Boards.ts` / `Etfs.ts` 提额 `limit: 200`；`Stocks.ts` 补齐分页、300ms 搜索防抖与全口径板块下拉；`BoardDetail.ts` 新增 `60/120/250/500` 日窗口切换；`DataTable.ts` 支持函数式复合 `rowKey` 消除重复键冲突。 | `frontend/vite.config.ts`<br>`frontend/src/api.ts`<br>`frontend/src/components/LineChart.ts`<br>`frontend/src/components/DataTable.ts`<br>`frontend/src/views/{Boards,Etfs,Stocks,Shadow,BoardDetail}.ts` |

---

## 3. P2 完备性与风控加固（P2-1 ~ P2-3）

| 编号 | 修复内容 | 主要文件 |
| --- | --- | --- |
| **P2-1** 风控与折溢价 | 1. 新增 `compute_etf_premium()`，净值滞后且期间除权/拆分时按 `adj_nav / adj_day` 折算净值，缺失因子置 `None` 防止误报折溢价红牌；<br>2. `cockpit.evaluate()` 支持 `market_state="trend_bear"` 熊市收紧右侧机会门槛（60% → 80%）；<br>3. 新增组合极端回撤熔断对照函数 `apply_drawdown_breaker()`。 | `backend/app/p8/snapshot.py`<br>`backend/app/p8/cockpit.py`<br>`backend/app/research/turnover_diag.py` |
| **P2-2** 状态、交互与安全 | 1. `/api/meta/status` 直接返回 `oos_label`，`StatusBar.ts` 正确展示 `LIVE 前瞻`；<br>2. `Cockpit.ts` 6 枚状态区胶囊绑定平滑滚动定位；<br>3. `serve_p8.py` 补齐 `/api/cockpit` 与 `/api/cockpit/stats`；<br>4. `main.py` `/health` 增加核心快照可用性与锚点检查，`_spa` 增加 `is_relative_to()` 路径穿越防御。 | `backend/app/p8/api.py`<br>`backend/main.py`<br>`scripts/serve_p8.py`<br>`frontend/src/components/StatusBar.ts`<br>`frontend/src/views/Cockpit.ts` |
| **P2-3** 排雷与熔断器 | 1. `schedule_daily.py` 纳入 `stock_suspend` / `stock_namechange` / `stock_basic` / `fin_forecast` 并自动重建 ST/退市表；<br>2. 抽离 `build_st_interval_rows()`，`roles.st_flags` 复用同一套全量更名序列截断逻辑，消除缺 `end_date` 导致的永久 ST 误判；<br>3. `TushareClient` 接入 `CircuitBreaker` 并用 `threading.Lock` 保护请求/失败计数。 | `scripts/schedule_daily.py`<br>`backend/app/sync/reference.py`<br>`backend/app/research/roles.py`<br>`backend/app/providers/tushare_client.py` |

---

## 4. 线上界面实测优化（5 项）

1. **图表精度与窗口选中态**：`LineChart.ts` 统一配置 Tooltip 数值格式化（均线保留 2 位小数、广度显示百分比）；`BoardDetail.ts` 窗口切换按钮区分 `.btn.ghost`（未选中）与 `.btn.active`（实心蓝），5 项机会条件与 4 项风险红牌分两组独立网格展示。
2. **雷达页口径隔离**：`Radar.ts` 新增 `口径` / `层级` 筛选栏（默认 `中证精确 / L1` W-buffer 主池），`观望区` 胶囊补齐口径与层级标识。
3. **ETF 榜去空行与 1280px 表格防截断**：`/api/rankings/etfs` 默认过滤无映射代码的空行（线上从 176 行收敛为 31 只真实映射 ETF）；`DataTable.ts` 支持 `ellipsis` 单行省略 + 悬浮 `title` 提示，压缩 `Etfs.ts` / `Stocks.ts` 宽度溢出；`Stocks.ts` 补齐 `所属板块` 列并修正 `EP分位` 配色语义（高 EP = 低估标绿）。
4. **文案与口径一致**：驾驶舱顶栏改为 `当前筛选板块可执行数 / 当前筛选总数`，`n_20d = 0` 统一显示 `活体胜率积累中`；清理 `discipline.py` 中裸露的 Markdown `**` 与反引号；ETF `实现成本` 显示为 `1.1%`，板块榜 `在池周` 显示为整数。
5. **移动端（≤640px）适配**：收紧顶栏/状态条高度，驾驶舱状态胶囊改为 2 列并增加图文间距，区头标题支持自适应换行，新闻日期与条数不折行粘连。

---

## 5. 每日数据更新与自动上传流程

项目采用 **Plan C（本地 Windows 计算 + 轻量快照自动推云端）**，已内置一键脚本 `deploy\publish.ps1`。

### 5.1 完整执行链路

```text
[本地 Windows] 每日收盘后（建议 18:30 以后，等 Tushare 申万指数与资金流发布完毕）
  │
  ├─ 1. scripts/refresh_now.py（加锁 data/.refresh.lock）
  │     ├─ check_fresh.py 检查缺失交易日
  │     ├─ scripts/schedule_daily.py：
  │     │    ├─ Layer 2 增量拉数（stock_daily/basic/adj/limit/moneyflow/margin/sw_daily/index_daily/etf_*）
  │     │    ├─ 排雷基础表增量（stock_suspend/namechange/basic/fin_forecast）+ 重建 ST/退市表
  │     │    ├─ 后复权 materialize_close_bwd → Layer 3（board_trend/breadth/dimension）
  │     │    ├─ Layer 4 轻量刷新（refresh_composite_only + refresh_w_buffer_only）
  │     │    └─ P8/P8.5 快照与影子账本（build_snapshots + compute_cockpit + zone_shadow）
  │     └─ 释放 data/.refresh.lock，日志落盘 data/findings/refresh_YYYYMMDD.log
  │
  └─ 2. deploy/sync_to_server.ps1
        ├─ 校验 data/.refresh.lock 不存在（防止打包半成品）
        ├─ 仅打包近 3 天更新的 data/{research,findings,normalized/index_daily}（排除 *.tmp / *.log）
        ├─ scp 上传至服务器 /tmp/invest2_sync.tgz
        ├─ 远端解包到 .sync_staging → 4 张单日快照表 rsync --delete 覆盖 → 其余表 rsync 合并 → trap 自动清理
        └─ 无需重启 invest2-api（DuckDB 视图基于文件 mtime 指纹自动重载新 parquet）
```

### 5.2 手动一键执行命令

```powershell
# 日常更新并自动上传云端（推荐）
powershell -ExecutionPolicy Bypass -File d:\Invest2\deploy\publish.ps1

# 仅补传数据（本地已刷新完毕时）
powershell -ExecutionPolicy Bypass -File d:\Invest2\deploy\publish.ps1 -SkipRefresh

# 改动了后端/前端代码或大回补后全量推送（注意：改了 backend/ 代码需 ssh 重启 invest2-api）
powershell -ExecutionPolicy Bypass -File d:\Invest2\deploy\publish.ps1 -Full
```

### 5.3 配置 Windows 计划任务实现每日自动更新与上传

建议在 **交易日 19:00** 触发主任务，并在 **21:30** 配一次幂等兜底重试（防止 Tushare 某天 `sw_daily` 延迟发布导致 19:00 退出码 `1`）：

```powershell
# 以管理员或当前用户权限在 PowerShell 中创建每日 19:00 自动任务
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File D:\Invest2\deploy\publish.ps1" `
    -WorkingDirectory "D:\Invest2"

$trigger1 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 19:00
$trigger2 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 21:30

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName "Invest2-Daily-Publish" `
    -Action $action `
    -Trigger @($trigger1, $trigger2) `
    -Settings $settings `
    -Description "Invest 2.0 每日收盘后增量刷新数据并自动同步至线上服务器"
```

### 5.4 日常运维检查点

1. **查看日志**：每次运行日志自动追加在 `data/findings/refresh_YYYYMMDD.log`。
2. **退出码含义**：`0` = 全部更新并同步成功；`1` = 当日上游部分数据（常见 `sw_daily`）尚未发布，21:30 兜底任务会自动补齐，**重复执行完全幂等**。
3. **何时需要重启云端服务**：日常纯数据同步 **不需要重启** `invest2-api`（`views.py` 检测到 parquet 文件 `mtime` 变化会自动重建 DuckDB 视图）；只有修改了 `backend/` Python 代码后，才需执行：
   ```powershell
   ssh root@180.76.54.211 "systemctl restart invest2-api && systemctl is-active invest2-api"
   ```
