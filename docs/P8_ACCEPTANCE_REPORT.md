# Invest 2.0 — P8 观察看板与全品种三维状态排行榜 验收报告

> 生成时间：2026-11-26T11:51:32Z　|　生成脚本：`scripts/build_p8_report.py`　|　数据锚点：`2026-11-24`
>
> 全部数字由脚本现场计算（接口返回体 + parquet 直读），不含手工填写。

## 验收结论：**PASS**

> **这个 PASS 的含义**：验收的是「展示层工程与口径」——接口只读、标签完整、分位可复核、影子账本只增不改。它**不代表信号有效**：W-buffer 仍是候选信号，等待 2027 年起干净样本外确认。

> **BURNED_OOS 声明**：当前锚点 `2026-11-24` 落在已烧毁区间内，看板所有来自该区间的数字都带 `BURNED_OOS` 标签，不得当作干净样本外。

## 0. 测试口径说明（环境限制）

本机沙箱内 **asyncio 事件循环不可用**（`asyncio.run(asyncio.sleep(0.1))` 即挂起），Starlette `TestClient` 与 `httpx.ASGITransport` 均无法运行。因此：

1. 契约测试改为 **`app.openapi()` 校验路径/方法 + 直接调用路由处理函数**，语义等价，只少了 ASGI 传输层；
2. 前端无法在本机用浏览器打开验证，改用 **TypeScript 类型检查 + 模板编译检查 + 模板作用域检查**三道静态关卡（均并入 `npm run build`），并已用「故意删除一个 setup 绑定」验证检查器确实会报错；
3. 本地真实运行需在你的机器上执行 `start_dashboard.bat`（那里 asyncio 正常）。

## 1. 看板数据源与新鲜度审计

| 模块 | 接口 | 底层表 |
| --- | --- | --- |
| 板块雷达 | `GET /api/radar` | `p8_board_rank, p6_turnover_periods, etf_board_map` |
| 板块榜 | `GET /api/rankings/boards` | `p8_board_rank, composite` |
| ETF 榜 | `GET /api/rankings/etfs` | `p8_etf_rank, etf_daily, etf_adj_factor, etf_nav, etf_board_map` |
| 个股榜 | `GET /api/rankings/stocks` | `p8_stock_rank, stock_daily_basic, composite` |
| 板块详情 | `GET /api/boards/{id}` | `board_trend, board_breadth, p8_stock_rank, news_board_signal, p7_vehicle_compare` |
| 影子账本 | `GET /api/shadow/ledger` | `p8_shadow_log` |
| 口径页 | `GET /api/methodology` | `静态常量（discipline.py）+ price_audit.PRICE_SETS` |
| 状态元信息 | `GET /api/meta/status` | `p8_board_rank, board_trend, composite, caliber_diff, index_daily` |

**逐表新鲜度（接口实测返回）：**

| 表 | 层 | 行数 | 最新日期 | 滞后天数 | 过期 |
| --- | --- | --- | --- | --- | --- |
| p8_board_rank | research | 175 | 2026-11-24 | 2 | 否 |
| p8_etf_rank | research | 176 | 2026-11-24 | 2 | 否 |
| p8_stock_rank | research | 13,177 | 2026-11-24 | 2 | 否 |
| board_trend | research | 318,241 | 2026-11-24 | 2 | 否 |
| composite | findings | 295,697 | 2026-11-24 | 2 | 否 |

锚点日 `2026-11-24`；`stale = False`，原因：无。

**过期告警实测**：当前锚点距今天 2 天，阈值 7 天，判定为新鲜。告警逻辑由 `age_days > 7` 与「锚点 ≠ 行情最新日」两条触发，前端状态条标红并列出具体表名——不会静默展示旧数据。

双口径差值监控：`2026-11-24` 差 -2.64pp，阈值 5.00pp，告警 否。

市场状态：`trend_bear`（000985 的 60 日趋势 -19.82%）。

## 2. 板块雷达与载体抽查（3 个板块-期）

抽取规则：进场区、持仓区、观望区各取排名最靠前的一个（确定性，不挑结果）。

| 板块 | 区间 | 榜内排名 | 复算排名 | 一致 | 映射 ETF | 可执行一致 | 现金空位 | 空位一致 | 在池周 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 金融（csi_exact L1） | Top2 进场区 | 2 | 2 | ✅ | 512070.SH | ✅ | 0% | ✅ | 0 |
| 消费（csi_exact L1） | 持仓区 | 1 | 1 | ✅ | 515170.SH | ✅ | 0% | ✅ | 5 |
| 信息（csi_exact L1） | 观望 | 4 | 4 | ✅ | 159582.SZ | ✅ | 0% | ✅ | 0 |

> 复算排名 = 当天同 (caliber, level) 组内按 `composite_pct` 降序的秩，直接从 `composite` 表算，不经过看板代码路径。三者全一致说明雷达展示的就是落盘事实，不是二次加工。

## 3. 全品种排行榜抽查（三榜各 3 条）

**板块榜**（强度分位 vs 由 `composite.composite_pct` 现场复算的分位）：

| 板块 | 榜单强度分位 | 复算分位 | 一致 |
| --- | --- | --- | --- |
| 消费 | 100.00 | 100.00 | ✅ |
| 一般零售 | 70.97 | 70.97 | ✅ |
| 环境治理 | 0.81 | 0.81 | ✅ |

**ETF 榜**（与 `etf_board_map` 的映射一致性 + 关键状态；「对板指偏离」= ETF 与板指日收益差的 60 日标准差，含成分差异与折溢价，**不是跟踪误差**）：

| ETF | 所属板块 | 20日动量 | 折溢价 | 对板指偏离 | 映射一致 |
| --- | --- | --- | --- | --- | --- |
| 515220.SH 国泰中证煤炭ETF | 煤炭指数 | -6.4% | 0.04% | 8.2% | ✅ |
| 159582.SZ 博时中证半导体产业ETF | 电子 | 7.3% | -0.09% | 26.8% | ✅ |
| 515220.SH 国泰中证煤炭ETF | 煤炭 | -6.4% | 0.04% | 8.2% | ✅ |

**个股榜**（抽排雷样本，核对标签与展示价）：

| 代码 | 名称 | 角色 | 排雷原因 | 展示价 v_close_fwd | 真实收盘 |
| --- | --- | --- | --- | --- | --- |
| 000552.SZ | 甘肃能化 | excluded | 扣非为负、经营现金流为负 | 2.13 | 2.13 |
| 603567.SH | 珍宝岛 | excluded | 预亏/首亏/续亏、扣非为负 | 4.02 | 4.02 |
| 920021.BJ | 流金科技 | excluded | 扣非为负 | 8.18 | 8.18 |

**黑盒总分字段扫描**：三张榜全部列名中命中 `score/rating/recommend/target_price` 的字段：无。

> 展示价与真实收盘的差异来自前复权：`v_close_fwd = close × adj_t / adj_latest`。锚点晚于或等于最新因子日，因此展示价**不高于**真实价（方向由单测锁定）。

## 4. 只读验证

调用全部 7 个接口（含板块详情、影子账本、口径页）前后，对 14 张上游表计算内容指纹：**变化 0 张**。

全部一致 —— FastAPI 与 DuckDB 视图层没有任何写路径。

另有源码级约束（单测强制）：`views.py` 不含 INSERT/UPDATE/DELETE/CREATE TABLE；`api.py` 不引用任何写入函数；`snapshot.py` 只写 `p8_*` 四张表。

## 4.1 价格消费方枚举（谁在读复权价）

| 模块 | 消费点 | 断言 | 结果 | 证据 |
| --- | --- | --- | --- | --- |
| p7_engine | 个股持有期收益/估值（_c_close） | close_adj == close × adj_factor | ✅ | max_rel_diff=0.00e+00 |
| p7_engine | 源码 | 包含 adj_factor 合并与 close_adj 计算 | ✅ | — |
| etf_map | ETF 载体收益（return_between） | 等于复权收益且不等于未复权收益 | ✅ | resolver=0.001427 adj=0.001427 raw=-0.050255 |
| etf_map | 源码 | 包含 etf_adj_factor 合并 | ✅ | — |
| roles | 角色特征 ret20（_price_features） | 与复权口径独立重算一致 | ✅ | max_abs_diff=0.00e+00 |
| p8.snapshot | 展示价 v_close_fwd | close × adj_t / adj_latest | ✅ | max_rel_diff=0.00e+00 |
| backtest | 板块持有期收益（_board_ret） | 等于板指收盘比（价格指数，不复权） | ✅ | diff=0.00e+00 |

共 7 项，全部通过 = ✅；覆盖模块：backtest, etf_map, p7_engine, p8.snapshot, roles。该检查已接入 `scripts/build_p8_snapshot.py`（每次例行刷新都会跑），新增模块若绕过复权取价，这里会多出一行未覆盖或直接断言失败。

角色特征口径：抽 20 个板块日、3,288 个观测独立复算，与复权口径最大差 0.00e+00，与未复权口径平均差 0.34% —— 判定已复权 = ✅。

> 注意：板指与基准**故意不复权**（价格指数），这是口径选择而非遗漏；上面 `backtest` 一行的断言正是「等于板指收盘比」。

## 5. 免责与标签完备性

**接口层**（基准声明与免责文案由后端强制注入，前端不可省略）：

| 接口 | 基准声明 | 免责文案 | 含标签/数据段 |
| --- | --- | --- | --- |
| `meta` | ✅ | ✅ | ✅ |
| `radar` | ✅ | ✅ | ✅ |
| `boards` | ✅ | ✅ | ✅ |
| `etfs` | ✅ | ✅ | ✅ |
| `stocks` | ✅ | ✅ | ✅ |
| `detail` | ✅ | ✅ | ✅ |
| `shadow` | ✅ | ✅ | ✅ |
| `methodology` | ✅ | ✅ | ✅ |

**前端源码覆盖**（16 个 TS 文件扫描）：

| 项 | 关键文案 | 命中文件数 | 示例 |
| --- | --- | --- | --- |
| 免责文案 | 不构成任何投资建议 | 1 | App.ts |
| 状态分位提示 | 状态分位（0–100） | 3 | Boards.ts、Etfs.ts、Stocks.ts |
| BURNED_OOS 标签 | BURNED_OOS | 2 | BoardDetail.ts、Methodology.ts |
| SHADOW_LIVE 标签 | SHADOW_LIVE | 1 | Shadow.ts |
| 展示价口径 | v_close_fwd | 3 | BoardDetail.ts、Stocks.ts、api.ts |

> 说明：静态扫描只能证明「文案存在于源码」。雷达页与详情页的 `BURNED_OOS` 标签是**由接口 `oos_label` 字段动态渲染**的（锚点落在烧毁区间就必然显示），该行为由 `test_p8_api.py::TestRadar::test_burned_oos_labelled` 覆盖，不依赖源码里写死字样。

> 负面清单：接口返回体做递归键名扫描，`opportunity_score` / `total_score` / `recommendation` / `buy_signal` / `sell_signal` / `rating` / `target_price` 全部零命中（单测 `test_p8_api.py`）。

## 6. 交接三笔与影子账本首次冻结

| 交接项 | 落点 | 核验 |
| --- | --- | --- |
| #1 P7 报告 9.5 勘误 | 排名改为 `板指 > ETF > 个股`；写明「ETF 优先靠可执行性」；~~ETF 实现成本 ~1.1pp/年~~ → **2026-11-30 勘误：真实缺口 3.43pp/年，见 `P7_ACCEPTANCE_REPORT.md` §10** | `docs/P7_ACCEPTANCE_REPORT.md` 含新排名 ✅、含 §10 勘误 ✅ |
| #2 三套价格分工移植 | 六行分工表（含未复权角色特征、前端 `v_close_fwd`）写入 `docs/P8_DESIGN.md` §0.2 | ✅ |
| #3 基准口径声明模板 | `discipline.BENCHMARK_DISCLAIMER`，全接口注入 | ✅ |

**影子账本首次冻结**：175 行 / 1 个交易日 / 首日 `2026-11-24` / `segment = ['SHADOW_LIVE']`。重复冻结返回 `already_frozen` 且不新增行（单测锁定）。

## 7. P9 预案：2027 年干净样本外检验（预注册草案）

**触发条件**：`2024-07-01 ~ 2026-11-24` 为 BURNED_OOS，不可复用；干净样本自 `2026-11-25` 起累积，要求至少 **24 个月**（≥ 104 个周频调仓期）才做首次判定。

**判定对象**：W-buffer（Top2 进 / Top5 出）在 A 轨（csi_exact L1，10 选 3）上的净超额。

**门槛（沿用 P5/P6 已预注册值，不得事后调整）**：

| 项 | 阈值 | 来源 |
| --- | --- | --- |
| 事件样本量 | 每段 pooled events ≥ 30 | P6 升级门禁第 1 条 |
| 两段胜率稳定性 | \|IS1 − IS2\| ≤ 10pp | P6 升级门禁第 2 条 |
| 单侧显著性 | IS 合并胜率 Wilson 95% 下界 > 50% | P6 升级门禁第 3 条 |
| 随机对照 | 1000 次同频同规则随机，P99.2 | P5 判定标准 |
| 等权对照 | 净超额须同时跑赢同频等权 | P5 双条标准 |
| 成本口径 | 板指 0.10% 单边、ETF 同口径、个股分层滑点 + 分段印花税 | P7 §2 |

**评估区间与冻结校验（必须显式执行，不得省略）**：

- 评估区间起点 **≥ `2026-11-25`**（影子账本首个可冻结日之后），终点为判定当日；起点不得早于该日，也不得用 `BURNED_OOS` 区间内的任何一天充数；
- 判定前先对影子账本做 **manifest 校验**：读取区间内每日冻结记录的条数与内容指纹，与当日写入时落盘的值逐一比对，任一天缺失或被改写即中止判定；
- 账本行数、指纹与区间写入本报告附录，作为「区间没被动过」的可核验证据。

**执行顺序（写死，避免看完结果再改）**：

1. 先冻结影子账本区间，锁定评估起点与终点，落盘 manifest 指纹；
2. 只跑一次 W-buffer，不做任何参数变体；
3. 先出「是否跑赢随机 P99.2」与「是否跑赢等权」两条硬判定，再出归因与分状态拆解；
4. 若两条都过 → 进入 P10 产品化；任一条不过 → 维持「候选信号」定性，不再加参数抢救。

**统计纪律**：Bonferroni 已按假设数校正到 P99.2，新样本不得再降低分位；任何在看过结果后新增的门槛都视为无效。

## 8. 本阶段勘误记录

| 位置 | 问题 | 处理 |
| --- | --- | --- |
| `snapshot._forward_close` | 前复权公式写反：`close × adj_latest / adj_t`（会放大价格，实测单只最高 +4.2%） | 改为 `close × adj_t / adj_latest`，并由单测锁定「展示价 ≤ 真实价」 |
| `p8/snapshot._risk_tags` | 左连接产生的 NaN 被 `bool(nan)` 判为 True，导致全市场被标 ST | 改为显式 NaN 判假，修复后排除率与 P7 的 43% 对齐 |
| P7 报告 9.1 价格表 | 把角色特征 ret20/dd20 归到「复权」行，实际是未复权 | 单列一行并给出量化偏差（1.2% 标签翻转），P7 实现不改 |

---

## 附录：影子账本 manifest（P9 判定前需复核）

| 冻结日 | 行数 | 内容指纹 |
| --- | --- | --- |
| 2026-11-24 | 175 | 078b00a78547ff8654521b3bb2d7ab39 |

> P9 判定前必须逐日复核上表：行数或指纹与当日写入不一致，说明账本被改写，判定无效。

## 附录：关键表内容指纹

| 表 | 指纹 |
| --- | --- |
| findings/backtest_periods | `c9a94a6f6f4370ac7744644f92d1517f` |
| findings/backtest_summary | `28fc5ca7eb4a4cb92fc1f2d90dc795dd` |
| findings/composite | `51180e5279d6e960f2ecf4c8a4cab00b` |
| findings/etf_board_map | `7e666d4e0266d1709b2977a7fe7cf417` |
| findings/p6_turnover_diag | `fc0609c47b26756d3ca28a96daa5a034` |
| findings/p6_turnover_periods | `126b1f8dc112146da7fb32d86c4062a4` |
| findings/p7_attribution | `e4753717feb1ee312ba04ef71893354c` |
| findings/p7_vehicle_compare | `a5c36af355a6dfe7c44e0daa5227b849` |
| findings/signal_stats | `ef8d0031cfd9edeb2840ef9553adfc70` |
| research/board_breadth | `1ddf668ac9b89ca3683686cc3a24a045` |
| research/board_dimension | `f6b8d22e5eb5534bf70ef5d41b171c20` |
| research/board_trend | `9dd035204d681b955963797e1fb25e78` |
| research/p7_role_snapshot | `d0ea3201caf409e5c71368ffcfb695d2` |
| research/vehicle_quality | `ea7a0e8fe95c9978d458f5743150f89b` |

*报告由 `scripts/build_p8_report.py` 于 2026-11-26T11:51:32Z 自动生成。*
