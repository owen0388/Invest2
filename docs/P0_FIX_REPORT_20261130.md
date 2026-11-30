# P0 缺陷修复报告

- 执行时间：2026-11-30 13:16 ~ 14:30
- 依据：`docs/AUDIT_P0_REVIEW_20261130.md`（17 条成立 / 1 条部分成立）
- 口径：**代码全改 + 补回归测试 + 重跑受影响产物**。不修改任何预注册门槛（`SLIPPAGE_TIERS` 数值、`TOP_N_CHOICES`、门禁阈值一律不动），只修「算错」和「读错」。
- 测试：基线 497 项 → 现在 **510 项全过**（新增 13 项回归测试，见 §4）

---

## 1. 修复清单

| 编号 | 判定 | 处理 | 主要文件 |
| --- | --- | --- | --- |
| P0-1.1 停牌跨期收益抹零 | 成立 | **已修**：面板按交易日历 reindex + 价格 ffill，新增 `has_quote` 标记 | `p7_engine.py:_load_market_panel` |
| P0-1.2 卖出顺延粒度 | 成立 | **已修**：主循环改为**按交易日推进**，非调仓日逐日重试挂起卖出 | `p7_engine.py:simulate_stock_portfolio` |
| P0-1.3 负现金杠杆 | 成立 | **已修**：预算 `min(total/n, 现金/剩余可买数)`，并加 `cash/(1+rate)` 兜底 | 同上 |
| P0-2.1 滑点量纲 | 成立 | **已修**：`amount`（千元）×1000 转元后再套阈值；阈值本身不变 | `p7_engine.py:compile_panel/_amt20` |
| P0-2.2 前端金额量纲 | 成立 | **已修**：新增 `moneyFromQian` / `moneyFromWan`，替换 5 处列格式化 | `lib/format.ts` + 4 个视图 |
| P0-3.1 accel 双口径与未来信息 | 部分成立 | **已修**：`rev_accel` 与 `accel_ind` 统一为「环比上一季」，且上一期改为 as-of | `fundamental.py:_load_income/_load_indicator` |
| P0-3.2 退市僵尸股残留 | 成立 | **已修**：`_membership_long(..., drop_dead=True)` 过滤退市/out_date；`resolve_pit(max_age_days=400)` | `breadth.py`、`fundamental.py`、`dimensions.py` |
| P0-3.3 ETF 候选池幸存者偏差 | 成立 | **已修**：候选池与流动性排序均改为 as-of | `etf_map.py:_candidates_for/_liquid_universe` |
| P0-3.4 准入跨期 | 成立（性质为全样本选因子） | **参数化**：`evaluate_admission(periods=...)`，默认行为不变（见 §5） | `composite.py` |
| P0-3.5 T 日收盘零延迟成交 | 成立（未声明） | **已加对照轨**：`simulate(exec_lag=1)`，用 T-1 信号 T 日收盘成交 | `backtest.py` |
| P0-4.1 个股 EP 写成 1/PB | 成立 | **已修**：改为 `1/pe_ttm` | `snapshot.py:build_stock_rank` |
| P0-4.2 复权因子断档回退 1.0 | 成立 | **已修**：统一 `adj_utils.attach_adj_factor`（ffill→bfill→仅全缺失兜底 1.0）；`zone_shadow` 改带 40 天回看窗口 | `adj_utils.py`、`adjust.py`、`etf_map.py`、`zone_shadow.py` |
| P0-5.1 硬编码 20261231 | 成立 | **已修**：`fetch_end()` / `default_end_iso()` 动态「当年+1」 | `datasets.py`(16 处)、`adjust.py`、`trend.py` |
| P0-5.2 跨年分区双存 + 非原子写 | 成立 | **已修**：`replace_year_partition` 改「写 tmp → os.replace」，新增 `drop_stale_years`；查询加 `trade_date = max()` 锚点 | `lake.py`、`snapshot.py`、`api.py` |
| P0-5.3 ETF 排序 500 | 成立（线上复现） | **已修**：`board_strength_pct` → `strength_pct`（后端白名单 + 前端选项） | `api.py`、`Etfs.ts` |
| P0-5.4 映射累积 + 偏离度覆盖 | 成立 | **已修**：`_load_etf_map()` 按 `as_of_date` 取末期；偏离度键改 `(etf_code, board_id)` | `snapshot.py` |

### 几处实现要点

**停牌与顺延是一件事**：把主循环从「按调仓日」改成「按交易日」后，两个问题同时消失——停牌期的价格由 ffill 连续，复牌跳空在复牌当天一次性计入；被跌停/停牌挡住的卖出在**下一个交易日**就重试，不再拖到下一个调仓日（实测 `deferred_sell_day_retries` 与 `blocked_sell_events`）。

**滑点为什么不能改阈值**：`SLIPPAGE_TIERS` 是预注册的，动它等于事后调参。正确做法是把输入换算成阈值所用的单位（元），阈值一个数都不动。

**复权因子统一出口**：`adj_utils` 里写死「ffill → bfill → 仅整段缺失兜底 1.0」。`p7_engine` 与 `snapshot` 本来就是这么做的，现在其余三处也走同一个函数，避免第五种写法。

**分区写**：旧实现的 `unlink` 是「为了不留幽灵行」，但它把原子性牺牲了。新实现直接「整分区覆盖写 + 原子替换」，既不留幽灵行，也不会让读者撞上文件不存在。

---

## 2. 未改动 / 只参数化的项

| 项 | 原因 |
| --- | --- |
| P0-3.4 准入窗口 | 把默认窗口从 `("2020-2022","2023-2026")` 改成不含 OOS 会**改变 P4 锁定的因子集**，属于口径变更而非 bug 修复。已提供 `periods=` 参数，改不改由你决定；要改则必须重跑 P4/P5 并重新验收。**当前默认仍沿用原窗口，相关结论继续标注 `BURNED_OOS`。** |
| P0-3.5 `next_open` | 板块层做不到：`board_trend` 只存收盘价，没有指数开盘价，做真开盘成交要新增数据源。已用 `exec_lag=1`（T-1 信号、T 日收盘成交）作为等价对照轨，并留了 `open_adj` 字段供个股层将来直接用。 |
| 预注册阈值 | `SLIPPAGE_TIERS`、`TOP_N_CHOICES`、P6 门禁阈值、Wilson 下界 —— **一个都没动**。 |

---

## 3. 重跑与结论变化（关键）

### 3.1 P7 三载体（IS 段，净超额 vs 000300）

| 载体 | 修复前 | 修复后 | 变化 |
| --- | --- | --- | --- |
| 板块指数 | +6.06pp | +6.06pp | 不变（未受改动影响，可作对照） |
| 映射 ETF | +6.52pp | **+2.63pp** | −3.89pp |
| 个股 core N=3 | +5.50pp | **+7.00pp** | +1.50pp |
| 个股 core N=5 | +1.24pp | +2.63pp | +1.39pp |
| 个股 elastic N=3 | −0.15pp | +1.85pp | +2.00pp |
| 个股 elastic N=5 | +5.89pp | **+6.29pp** | +0.40pp |
| 个股 leader N=3 | −26.40pp | −27.50pp | −1.10pp |
| 个股 leader N=5 | −29.93pp | −31.82pp | −1.89pp |
| 同池随机 N=3 | −9.44pp | −16.79pp | −7.35pp |

**结论必须改**：`P7_ACCEPTANCE_REPORT.md:202` 原文「个股载体在 IS 段**没有任何**「角色 × N」组合跑赢板指，最接近的是 elastic N=5（+5.89pp），仍差 +0.17pp」——现在 **core N=3（+7.00pp，高出 +0.94pp）与 elastic N=5（+6.29pp，高出 +0.23pp）都已微幅跑赢板指**。

但要如实说明：两个差值（+0.94pp、+0.23pp）仍在成本与执行假设的噪声量级内，**不足以支撑「个股载体优于板指」的实践结论**。真正的结论变化是：从「一个都没跑赢」变成「有两个微幅跑赢，但幅度不构成证据」。

### 3.2 顺带发现的第二个偏差：ETF 的历史可执行率被高估

修复后 `映射 ETF` 的 IS 段 **现金空位 15.35%**（`cash_slot_share=0.1535`），OOS 段为 0。也就是说：旧结果里「每个板块都能找到 ETF」是**用 2026 年的存活名单回看历史**造出来的假象；按 as-of 重建候选池后，2019-2024 年有 15% 的板块当期根本没有可执行 ETF。

这解释了 ETF 载体从 +6.52pp 掉到 +2.63pp——不是收益变差，是**以前用未来信息填上了那些空位**。

### 3.3 OOS 段数字不稳定（需注意）

两次 P7 重跑之间，BURNED_OOS 的板指超额出现 11.15 → 11.77 → 10.09 的变化，而 IS 段两次完全一致。原因是 P6 重算后 `p6_turnover_periods` 的 OOS 段末期调仓边界变了，最后一个持有期多/少几天会通过年化放大。

**这不影响「OOS 不是干净样本外」的判断**（那由准入窗口决定），但说明 OOS 的年化数字对区间末端敏感，引用时必须以同一次重跑的表内数字为准，不要跨次拼。

---

## 4. 测试

新增 `tests/test_p0_fixes.py`（13 项），逐条盯住这次的修复点：

| 测试 | 盯什么 |
| --- | --- |
| `TestAdjFactorFfill::test_gap_is_carried_forward` | 断档日因子必须沿用 3.2，不能回退 1.0 |
| `test_only_all_missing_falls_back_to_one` | 只有整段无因子才兜底，且被标记 |
| `test_leading_gap_uses_first_known_factor` | 区间起点早于首个因子日时向后取 |
| `TestSlippageUnit::test_amount_in_thousand_yuan_maps_to_correct_tier` | 10 亿成交额必须命中 0.05% 档 |
| `test_suspension_gap_is_counted_once_not_dropped` | 停牌两天后复牌 −30% 必须计入 gross |
| `test_sell_deferred_to_first_tradable_day` | 跌停次日即卖出，不等下一个调仓日 |
| `test_cash_never_goes_negative` | 保留仓位涨大后不得出现负现金 |
| `TestResolvePitStaleness` ×2 | >400 天陈旧财报置空；不传上限时保持旧行为 |
| `TestPartitionReplace::test_replace_drops_ghost_rows_and_stale_years` | 整分区覆盖 + 清理旧年份 |
| `TestApiWhitelist` | ETF 排序白名单与快照列名一致 |
| `TestExecLag` ×2 | lag=1 用 T-1 信号；lag=0 与旧行为一致 |

运行结果：**510 passed / 0 failed**（基线 497 + 新增 13）。

前端：`npm run build` 通过（27 modules），`tsc --noEmit` 无报错，模板与作用域检查全过。

---

## 5. 重跑产物清单

| 产物 | 状态 |
| --- | --- |
| `p7_role_snapshot` / `p7_vehicle_compare` / 归因 / 执行约束 | 已重算（545 s，1000 种子） |
| `board_fundamental` | 已重算（317,828 行） |
| `p6_turnover_*` / `p6_diagnostic_*` / `composite_v3` / `p6_backtest_v3` | 已重算 |
| `p8_board_rank` / `p8_etf_rank` / `p8_stock_rank` / 驾驶舱 / 影子 | 已重算（167 s） |
| 驾驶舱分布 | 风险 4 / 右侧 2 / 左侧 31 / 临界 **124** / 趋势 1 / 常态 **13**（1 个板块从常态迁到临界，源于 P7 角色快照重算） |

**尚未重算**（会引发 P4/P5 结论重基线，需单独发起）：
`board_dimension`（`drop_dead` 影响其成员集）→ `composite` → P4 回测 / P5 路线判定。
在这些跑完之前，P8 看板用的是「旧维度 + 新展示」的组合，数值自洽但未反映成员过滤修复。

---

## 6. 建议的下一步

1. **重基线**：`refresh_layer3` → `refresh_findings` → `refresh_p5`，让 `board_dimension`/`composite` 吸收成员过滤修复，然后重出 P4/P5 验收。这是唯一能让「基本面层」与代码一致的路径，但会改变 P4/P5 的既有数字。
2. **上线同步**：本轮改了前端与展示层，需要 `deploy\publish.ps1 -Full` 推一次；服务器不需要改代码以外的东西。
3. **P7 报告勘误**：`P7_ACCEPTANCE_REPORT.md` 第 201/202 条已按 §3.1 改写，并加勘误节。
