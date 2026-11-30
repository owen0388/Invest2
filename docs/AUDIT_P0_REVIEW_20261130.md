# P0 缺陷清单核查报告（只核对，不修复）

- 核查时间：2026-11-30
- 对象：外部提交的 5 组 P0 指控（P0-1 ~ P0-5，共 18 条子claim）
- 方法：逐条回到源码取证（文件:行），能线上复现的直接复现；对"会不会翻转已有结论"的，用已落盘的 `p7_vehicle_compare` 数据量化。
- 结论口径：**成立 / 部分成立 / 不成立**；必要性分 **必改 / 应改 / 可选 / 不必**。

---

## 0. 结论速览

| 编号 | 指控 | 判定 | 严重度 | 修复必要性 |
| --- | --- | --- | --- | --- |
| P0-1.1 | 停牌跨期收益被抹零 | **成立** | 中 | 应改 |
| P0-1.2 | 卖出顺延粒度违背契约 | **成立** | 中 | 应改 |
| P0-1.3 | 买入预算不受现金约束 → 负现金杠杆 | **成立** | 高 | **必改** |
| P0-2.1 | 滑点阈值单位错配（千元 vs 元） | **成立** | **极高** | **必改** |
| P0-2.2 | 前端金额 1e3/1e4 倍量纲错配 | **成立** | 中 | **必改**（纯展示，成本低） |
| P0-3.1 | 财务指标取"最终版本"引入未来信息；accel 双口径 | **部分成立** | 中 | 应改 |
| P0-3.2 | 退市僵尸股财报永久残留 | **成立** | 中 | 应改 |
| P0-3.3 | ETF 候选池按最新日预筛（幸存者偏差） | **成立** | 中 | 应改 |
| P0-3.4 | V1 准入跨期 | **成立**（性质需更正） | 中 | 可选 |
| P0-3.5 | T 日收盘信号按 T 日收盘价成交 | **成立**（未声明） | 中 | 应改（加对照轨） |
| P0-4.1 | 个股 EP 误写为 1/PB | **成立** | 高 | **必改** |
| P0-4.2 | 复权因子 `fillna(1.0)` 未 ffill | **成立** | 高 | **必改** |
| P0-5.1 | 硬编码 `20261231`（31 天后断更） | **成立** | **极高** | **必改（最急）** |
| P0-5.2 | 跨年分区双存 + 分区写非原子 | **成立** | 高 | **必改** |
| P0-5.3 | ETF 榜排序 `board_strength_pct` 崩溃 | **成立（已线上复现 500）** | 高 | **必改** |
| P0-5.4 | ETF 映射多期累积 + 偏离度单键覆盖 | **成立** | 高 | **必改** |

> 一句话：**这份清单不是"危言耸听"，18 条里 17 条在代码里能指到具体行，其中 2 条会在 31 天内让系统停更，1 条已经在线上报 500，2 条会让"个股载体打不过板指"这个 P7 结论翻转。**

---

## 1. P0-1 个股回测引擎

### 1.1 停牌跨期收益抹零 —— **成立**

`backend/app/research/p7_engine.py:244-245`

```python
# 停牌日可能没有行情行：补进索引，确保「停牌 = 不能交易」可被查询
return {c: g.set_index("trade_date").sort_index() for c, g in px.groupby("ts_code", observed=True)}
```

注释承诺"补进索引"，实现里没有任何 `reindex(calendar)` / `ffill`。后果链：

- `p7_engine.py:507` `r = (p1/p0 - 1.0) if (p0 and p1 and p0 > 0) else 0.0`；
- 若持仓股在 `t_next` 停牌，`_c_close(..., t_next)` 返回 `None` → 当期收益记 **0.0**；
- 下一期 `p0` 仍是 `None` → 再记 **0.0**；复牌那天的跳空（可能 -30%）从此段净值里消失。

**一处需要更正原清单**：交易约束本身没有坏。`_tradable_c`（`:277-294`）在无行情行时返回 `no_quote`，所以"停牌不能交易"是生效的；坏的只是**估值与收益**。原清单说"第245行未做任何索引补齐"是对的，但不必担心它把停牌股当成可交易。

**影响面**：仅 P7 个股载体净值。方向不确定（暴涨暴跌都会被吞）。**未量化**——需要统计"持仓股在调仓日恰好停牌"的期数才知道量级。

**必要性：应改**。正确性缺陷，但 P7 已关闭且结论主要看 gross，不紧急。

### 1.2 卖出顺延粒度违背契约 —— **成立**

`p7_engine.py:434` 主循环 `for step in plan:`，`plan` 由 `build_stock_plan` 按**周频调仓日**生成；`pending_sells` 的重试只发生在循环体内（`:452`）。

而 `docs/P7_DESIGN.md:133` 明文写着：

> 顺延至**首个可卖交易日**按当日收盘价成交，并**按真实持有期计成本**。

代码做到的是"顺延到下一个调仓日"（约一周），不是"首个可卖交易日"。**这是文档契约与实现的直接冲突**，比单纯的口径差异更严重——报告里写的执行规则，引擎没实现。

**必要性：应改**。要么改引擎按日推进，要么改文档承认"最坏顺延一周"。二者必须对齐。

### 1.3 买入预算不受现金约束 → 无息负现金杠杆 —— **成立**

`p7_engine.py:479-497`

```python
while queue and (len(positions) < top_n):
    ...
    budget = total / top_n          # ← 固定按总资产均分
    positions[c] = gross_budget
    cash -= gross_budget * (1.0 + rate)   # ← 没有 min(..., cash) 保护
```

`total = sum(positions) + cash`。若保留仓位因上涨而占比超过 `1/top_n`，`cash` 会直接变负 → **无成本融资**。同时保留股不做等权再平衡（`:446` 注释"直接汇总"），会持续放大这种偏离。

**影响面**：P7 个股载体的**毛超额与净超额同时被放大**（杠杆是免费的）。当前 gross 数字（见 §2）就建立在这个基础上。

**必要性：必改**。这是收益口径错误，且会污染后续任何"个股能否跑赢板指"的判断。

---

## 2. P0-2 滑点与金额量纲

### 2.1 滑点阈值单位错配 —— **成立，且是全清单里最影响结论的一条**

`p7_engine.py:47`：

```python
SLIPPAGE_TIERS = ((1e9, 0.0005), (3e8, 0.0010), (1e8, 0.0020), (0.0, 0.0035))
```

`backend/app/research/dimensions.py:71-73` 自己写了单位约定：

> 单位换算：moneyflow 金额为万元，**stock_daily.amount 为千元**；margin_detail.rzye 为元，circ_mv 为万元。

`compile_panel`（`:265-267`）与 `_amt20`（`:575-581`）直接拿 `amount` 求均值，**没有 ×1000**。于是 `amt20` 单位是千元：

- 日均成交 10 亿元 = **1e6 千元**，而最低档门槛是 `1e8`；
- 也就是说，**只有当一只股票日均成交超过 1 万亿元（1e9 千元）才会碰到第一档**。

结论：**全市场所有股票、所有调仓日，一律落在最低档 0.35% 单边（双边 0.70% + 印花税）**。

已落盘的 `p7_vehicle_compare` 印证了这一点——个股成本拖累高达年化 -7% ~ -15.4%，是同框架板指/ETF（-3.2% ~ -3.6%）的 2~4 倍：

| 载体 | 分段 | 毛超额 | 成本拖累 | 净超额 | 年化换手 |
| --- | --- | --- | --- | --- | --- |
| 板块指数 | IS | +9.45% | -3.39% | +6.06% | 16.3 |
| 个股-elastic N=5 | IS | +13.93% | -8.04% | +5.89% | 20.1 |
| 个股-core N=3 | IS | +12.83% | -7.33% | +5.50% | 18.3 |
| 个股-leader N=3 | IS | -14.83% | -11.57% | -26.40% | 40.2 |
| 个股-core N=3 | BURNED_OOS | +36.70% | -8.16% | +28.54% | 15.5 |

**这条会翻转 P7 结论。** `docs/P7_ACCEPTANCE_REPORT.md:202` 写的是：

> 个股载体在 IS 段没有任何「角色 × N」组合跑赢板指。最接近的是 elastic N=5（+5.89pp），仍差 +0.17pp。

0.17pp 的差距，落在"滑点从 0.35% 修正到 0.05%"的量级里。按成本近似线性折算（0.0035→0.0005 单边，含佣金与印花税的一次性往返成本约降到 1/3.6）：

- 个股-elastic N=5 IS：净超额 5.89% → 约 **+10.2%**，反超板指 +6.06%；
- 个股-core N=3 IS：5.50% → 约 **+9.8%**，同样反超。

**必要性：必改。** 不改，P7"个股载体不如板指"这句结论是建立在一个把所有人都当小盘股收 0.35% 的错误费率上的。注意：`leader` 的负结论**不受影响**（`:204` 已声明"不是成本问题"，其 IS 毛超额 -14.83% 本身为负）。

### 2.2 前端金额量纲 —— **成立**

`frontend/src/lib/format.ts:24-29` 的 `money()` 按"元"处理：

```ts
if (Math.abs(v) >= 1e8) return `${(v/1e8).toFixed(2)} 亿`;
if (Math.abs(v) >= 1e4) return `${(v/1e4).toFixed(1)} 万`;
```

但传给它的字段是：

| 字段 | 真实单位 | 传入值示例 | 显示结果 | 正确应为 |
| --- | --- | --- | --- | --- |
| `circ_mv`（Stocks.ts:81） | 万元 | 1,000,000 | `100.0 万` | **100.00 亿** |
| `amt20`（Stocks.ts:82 / Etfs.ts:60 / BoardDetail.ts:51 / Shadow.ts:62） | 千元 | 1,000,000 | `100.0 万` | **10.00 亿** |

`snapshot.py:169` 的 `amt20` 就是对 `amount` 的 20 日滚动均值，没有任何换算；`circ_mv` 也是原样透传。

**必要性：必改**，但成本极低（`format.ts` 加两个显式函数 + 4 处调用改签名）。注意这是**展示错**，不影响回测数字，但会让用户直接把 100 亿看成 100 万，性质上和"数据错了"没区别。

---

## 3. P0-3 未来函数 / 幸存者偏差

### 3.1 财务指标取"最终版本" + accel 双口径 —— **部分成立**

`fundamental.py:170-180`：

```python
final = (df.sort_values(["ts_code","end_date","ann"], kind="mergesort")
           .drop_duplicates(["ts_code","end_date"], keep="last")      # ← 取全历史最终版本
           .sort_values(["ts_code","end_date"], kind="mergesort"))
final["or_yoy_prev_period"] = final.groupby("ts_code")["or_yoy"].shift(1)
df = df.merge(key..., on=["ts_code","end_date"], how="left")          # ← 回填到所有版本
df["accel_ind"] = df["or_yoy"] - df["or_yoy_prev_period"]
```

- **成立部分**：`accel_ind` 的"上一期值"取自**含未来更正的最终版本表**，再 merge 回早期版本。这意味着 2020 年的 `accel_ind` 可能用到了 2025 年才披露的重述数据。`resolve_pit` 只保证"取哪个版本"，保证不了"被减的上一期是当时可见的"。
- **需要更正原清单**：`_load_income:134-144` 的 `rev_accel` 用 `end_prev`（去年同期）算 `YoY(t) − YoY(t−4Q)`，这本身是一个**合法定义**（同比增速的同比变化），不是"误用"。真正的问题是两个叫"加速度"的列数学定义不同：`rev_accel` 是**同比的同比**，`accel_ind` 是**环比上一季**。
- `:450` 的回退逻辑 `rev_accel.where(notna, accel_ind)` 会把这两种定义混进同一列。

**影响面**：`q_rev_accel` 分位。P6 结论里 6 个基本面因子只有 `q_ocf` 反向过门，`q_rev_accel` 本就未入选，所以对已有关闭结论影响有限。

**必要性：应改**。统一口径 + 让 `accel_ind` 的上一期也走 as-of。改动集中在 `_load_indicator`，不动 PIT 主流程。

### 3.2 退市僵尸股财报永久残留 —— **成立**

两处叠加：

1. `breadth.py:138` `_membership_long` 的申万分支：
```python
sub = stacked[stacked["in_date"] <= iso][["board_id","ts_code"]]   # 只有 in_date，无 out_date/退市
```
2. `fundamental.py:234-253` `resolve_pit` 用 `merge_asof(direction="backward")`，**没有陈旧度上限**（原清单建议的 400 天阈值确实不存在）。

于是某股 2021 年退市，它 2021 年那份财报会一直被 `backward` 延续到 2026 年，参与板块中位数。

**需要更正原清单一处**：`breadth.compute_breadth` **自己做了**退市与 ST 过滤（`breadth.py:194-206`，`delist_ok = ... > trade_date`），所以**广度层没有这个问题**；`dimensions.py:245` 复用 `_membership_long` 确实没过滤，但退市股在价格表里没有行，`merge` 后是 NaN，中位数会自动忽略——实际受害的主要是**基本面层**（财务值不需要当日行情，会一直算进去）。

**必要性：应改**。影响 `board_fundamental` 中位数与覆盖率，进而影响 `q_*` 分位。P6 已关闭且仅 `q_ocf` 入选，影响可控，但属于"看板展示的风险标签/基本面分位"的正确性问题。

### 3.3 ETF 候选池按最新日预筛 —— **成立**

`etf_map.py:319`

```python
latest = self._trade_dates[-1] if self._trade_dates else None
```

`_candidates_for` 用**全样本最后一天**（≈2026）的板块成分 + ETF 持仓，筛出 30 只候选；`_holdings_asof`（`:253-262`）在 `gap > MAX_HOLDING_AGE_DAYS(400)` 时返回空 → 2023 年清盘的 ETF 在 2026 年视角下"不可用"，直接被踢出候选池，`resolve(as_of)` 再怎么 as-of 重算也看不到它。

`_liquid_universe`（`:302-303`）同样用**全区间**成交额中位数排序。

docstring 说"粗筛只决定值得看一眼的名单，不决定最终结果"——这话只对"粗筛门槛松"成立，对"候选池本身被未来信息裁剪过"不成立。

**影响面**：P7 ETF 载体的历史可执行率与收益。方向偏乐观（活下来的 ETF 通常规模更大、跟踪更好）。

**必要性：应改**。但要注意：改完 ETF 载体的历史收益会变，P7 的"ETF 与板指几乎打平"需要重跑对账。

### 3.4 V1 准入跨期 —— **成立，但性质要更正**

`composite.py:61` `p1, p2 = "2020-2022", "2023-2026"`，而 `backtest.py:48` 的 `"2023-2026": ("2023-01-01", "2099-12-31")`、`:54` 的 `OOS = ("2024-07-01", "2099-12-31")` —— **准入用的第二段完整覆盖了 OOS 区间**。

所以：因子集是拿"含 OOS 的全样本"选出来的，再拿去做 OOS 验证。**这不是逐日 PIT 泄漏，而是全样本选因子**。

**需要更正原清单**：项目自己把这段标成了 `BURNED_OOS`（`p8_vehicle_compare` 里 segment 字面就是 `BURNED_OOS`），并在多处声明"不得包装成干净样本外"。也就是说，**这不是隐瞒，而是一个已知且被标注的方法论妥协**。

**必要性：可选**。若要让 OOS 变干净，正确做法是准入只用 ≤2024-06-30，然后 OOS 留作一次性验证。但那样等于把 P4/P5 的因子集重选一遍，工作量远大于收益。

### 3.5 T 日收盘信号按 T 日收盘价成交 —— **成立，且未在文档声明**

`backtest.py:286-296`：先按上一期收益漂移到 `t`，然后在 `t` 用当日算出的 `composite_pct` 换仓，收益按 `[t, t_next]` 计。也就是**信号用 T 日收盘、成交用 T 日收盘、零延迟**。

全仓 `docs/` 里只有 `P7_DESIGN.md:133` 提到"按当日收盘价成交"（针对顺延卖出），**没有一处声明"当日收盘信号当日收盘成交"这个整体假设**。

`margin_detail` 的披露时点问题成立：两融明细 T+1 盘前才可得，而 `cockpit` 的 `q_margin` 用的是当日值 → 看板在 T 日 16:30 刷新时，用的其实是第二天早上才会公开的数。

**必要性：应改（加对照轨，不改主轨）**。加一个 `execution_price="next_open"` 的对照，若能扛住，说明结论稳健；扛不住，就得改主口径。成本不高，且这是唯一能证伪"零延迟成交"的办法。

---

## 4. P0-4 个股 EP 与复权因子

### 4.1 个股 EP 写成 1/PB —— **成立，纯笔误**

`snapshot.py:272-275`

```python
if "pb" in basic.columns:
    basic["ep"] = np.where(basic["pb"] > 0, 1.0 / basic["pb"], np.nan)
```

`ep` 是盈利收益率 `E/P = 1/pe_ttm`，这里写成了 `B/P = 1/pb`。后果：`ep_pct` 与 `pb_pct` 完全负共线（`:291-292` 两次 `_pct_rank`），高 PB 的成长股会被打成"EP 极低"，而重资产亏损股反而拿到"EP 高分位"。

**范围限定**：只有**个股榜**错了。板块层的 `ep_med` 来自 `dimensions.py`，是真实 EP（`valuation` 那一组），不受影响。所以"P8 两条榜的估值口径打架"是成立的，但别扩大到板块维度。

**必要性：必改**。一行代码，但它是给用户看的"估值分位"，错了会直接误导。

### 4.2 复权因子 `fillna(1.0)` 未 ffill —— **成立，且有一处会永久污染**

三处都是"左连接后缺失直接填 1.0"，没有按标的前向填充：

| 位置 | 代码 | 风险 |
| --- | --- | --- |
| `adjust.py:47` | `merged["adj_factor"] = raw_adj.fillna(1.0)` | `close_bwd` 在断档日假暴跌 |
| `etf_map.py:113` | `merged["adj_factor"] = merged["adj_factor"].fillna(1.0)` | ETF 收益序列断点 → 影响载体画像与 `_board_deviation` |
| `zone_shadow.py:93` / `:238` | `px["adj_factor"].fillna(1.0)` / `e["adj_factor"].fillna(1.0)` | **最严重** |

`zone_shadow._etf_close_adj`（`:76-95`）的读取窗口是 **`start=day, end=day` 单日**：

```python
px  = read_dataset("etf_daily",       "normalized", start=day, end=day, ...)
adj = read_dataset("etf_adj_factor",  "normalized", start=day, end=day, ...)
...
px["adj_factor"] = px["adj_factor"].fillna(1.0)
```

当天 `etf_adj_factor` 晚到或缺失 → 累计复权因子从 3.x 掉回 1.0 → 写入 `etf_adj_close`；而 `zone_shadow` 的日志是**只增不改、冻结后不覆盖**的（`:122` 注释 `frozen_unchanged: True`）→ 这个错值会永久留在日志里，污染后续远期胜率/赔率回填。

**对照组说明**：`p7_engine._load_market_panel:236` 和 `snapshot.py:161` 都有正确的 `groupby(...).ffill()`。所以这是**模块间不一致**，不是全局缺能力——修的时候直接抄现成写法即可。

**必要性：必改**。`zone_shadow` 那处是"写进不可变日志"，越晚修，脏数据越多。

---

## 5. P0-5 时间炸弹与线上崩溃

### 5.1 硬编码 `20261231` —— **成立，31 天后全线停更**

`grep` 结果（`backend/app/sync/datasets.py` + `adjust.py` + `trend.py`）：

| 位置 | 内容 |
| --- | --- |
| `datasets.py:256` | `index_daily` `end_date="20261231"` |
| `datasets.py:408` | `trade_cal` |
| `datasets.py:516/527` | `suspend_d` / `namechange` |
| `datasets.py:578/602` | `fund_share` / `sw_daily` |
| `datasets.py:662-734` | 全部 `fin_*` 财务表 |
| `adjust.py:30` | `materialize_close_bwd(end: str = "2026-12-31")` |
| `trend.py:112` | `csi_members_asof(..., end or "2026-12-31")` |

2027 年首个交易日起，交易日历与行业指数都拉不到新数据 → 日更直接卡死。**这是全清单里唯一有明确到期日的问题**，也是唯一"不修就一定坏"的问题。

**必要性：必改（最优先）**。改法简单：`end_date` 用 `date.today().year + 1` 动态生成。但要注意——**改了以后 2026 年最后一个交易日的分区不会自动补**，需要重跑一次全量确认边界。

### 5.2 跨年分区双存 + 分区写非原子 —— **成立**

**双存**：`snapshot.py:414` 用 `replace_year_partition`，只替换"本次 DataFrame 里出现的年份"分区。现在盘上是 `data/research/p8_board_rank/year=2026` 单一分区；2027 年首日会写 `year=2027`，而 `year=2026` **不会被清理**。

**后果（已确认代码路径）**：

- `api.py:295` `_rank_query` 的 SQL 是 `SELECT ... FROM {view}{where} ORDER BY ... LIMIT`，**没有任何 `trade_date` 约束**；
- 于是 `/api/rankings/boards|etfs|stocks` 会把 2026 与 2027 两期榜单一起返回（行数翻倍）；
- `api.py:414` `board_detail` 是 `SELECT * FROM v_board_rank WHERE board_id = ?` + `records(head)[0]`，**无 ORDER BY**，取哪一行取决于扫描顺序 → 有可能永久停在 2026-12-31 那条。

**非原子**：`lake.py:200-208`

```python
for path in (target, target.with_suffix(".meta.json")):
    if path.exists():
        try:
            path.unlink()          # ← 先删
        except PermissionError:
            pass
return upsert_year_partition(...)  # ← 后写
```

删除与写入之间有窗口，并发读会拿到"文件不存在"→ 503；Windows 上删除失败时静默降级为 upsert → 新旧日期混存。**注释里说的"原子替换语义"在这里不成立**。

**必要性：必改**。三种改法（任选）：① p8_*_rank 改成无年分区单文件 + `os.replace` 原子替换；② 保留分区但在所有查询里显式 `WHERE trade_date = (SELECT max(trade_date) ...)`；③ 写入时先删旧年份分区。建议 ①+② 一起做（①解决双存，②防御性兜底）。

### 5.3 ETF 榜排序崩溃 —— **成立，已在线上复现**

| 环节 | 证据 |
| --- | --- |
| 前端传参 | `Etfs.ts:106` `<option value="board_strength_pct">板块强度</option>` |
| 后端放行 | `api.py:26-29` `ETF_SORT` 含 `"board_strength_pct"` |
| 实际列名 | `snapshot.py:216-221` 从 board 合并进来的列名是 **`strength_pct`** |
| 线上实测 | `GET /api/rankings/etfs?sort=board_strength_pct` → **HTTP 500** |

刚在生产环境（`127.0.0.1:8010`）复现：`sort=board_strength_pct -> 500 Internal Server Error`。即用户在看板 ETF 榜点"板块强度"排序，直接白屏报错。

**必要性：必改**。改法：`api.py:28` 的 `board_strength_pct` 改成 `strength_pct`，`Etfs.ts:106` 的 `option value` 同步改。

### 5.4 ETF 映射多期累积 + 偏离度单键覆盖 —— **成立**

**累积**：`snapshot.py:73` 与 `:140` 都是 `read_dataset("etf_board_map","findings")` 后**直接 merge**，没有按 `as_of_date` 去重；而 `cockpit.py:541-544` 明确写了对照处理：

```python
if "as_of_date" in emap.columns:
    emap = emap.sort_values("as_of_date").drop_duplicates("board_id", keep="last")
```

`etf_board_map` 是每日 as-of 快照，`refresh_findings` 每跑一次就多一期。项目历史上已经实测过 `176 → 352` 行翻倍（`fix` 记录在案）。现在只有一期，是因为今天日更走的是 composite_only；**下一次完整 `refresh_findings` 之后就会翻倍**。

**单键覆盖**：`snapshot.py:241` `out[code] = ...` 以 `etf_code` 为键。同一 ETF 映射到多个板块（如"中证金融"+"申万非银"）时，后写的覆盖先写的。注意 `p8_etf_rank` 本身已经修过这个（`:209` `etf_board_key = code@board`），说明作者知道问题，但 `_board_deviation` 的字典没跟上。

**必要性：必改**。`snapshot.py` 那两处各加三行去重即可，直接抄 `cockpit.py` 的写法。

---

## 6. 修复优先级建议（若要动手）

| 批次 | 内容 | 理由 | 预估改动 |
| --- | --- | --- | --- |
| **第 1 批（本周内）** | P0-5.1 硬编码日期、P0-5.3 排序 500、P0-2.2 前端量纲、P0-4.1 EP | 有到期日 / 线上已坏 / 一行改 + 纯展示 | 4 处，半天 |
| **第 2 批** | P0-2.1 滑点单位、P0-1.3 负现金杠杆 | 直接改写 P7 结论；必须先修再重跑 | 2 处 + 重跑 P7 |
| **第 3 批** | P0-5.2 分区与原子写、P0-5.4 映射去重、P0-4.2 复权 ffill | 数据正确性/未来可用性，不修会在跨年/多期后爆 | 4 处，1 天 |
| **第 4 批** | P0-1.1 停牌收益、P0-1.2 顺延粒度、P0-3.2 退市僵尸、P0-3.3 ETF 候选池 | 需要重跑对账，属于研究口径修正 | 3~5 天，含重跑 |
| **第 5 批（可选）** | P0-3.4 准入、P0-3.5 next_open 对照轨 | 方法论层面，影响"结论有多硬"而非"数对不对" | 按需 |

**重跑影响提醒**：第 2 批修完，`p7_vehicle_compare` 必须重跑，且 `P7_ACCEPTANCE_REPORT.md:202` 那句"没有任何角色×N跑赢板指"需要改写——按现有 gross 数据，`core` 与 `elastic` 在 IS 段大概率反超。第 4 批修完，`board_fundamental` 与 ETF 映射相关表都要重算。

---

## 7. 本次核查未覆盖 / 无法验证的部分

| 项 | 原因 |
| --- | --- |
| 停牌跨期收益的**实际影响幅度** | 需要统计"持仓股在调仓日停牌"的期数，本次只做静态核对 |
| `stock_suspend` 数据集是否真有数据 | 若为空表，`suspended` 恒 False，停牌股完全依赖"无行情行"来识别（结论不变，但值得单独确认） |
| `p8_zone_shadow_log` 里是否已有 1/3 倍错值 | 需要扫一遍日志里 `etf_adj_close` 与当日真实价的比值分布，未做 |
| 2027 年跨年行为 | 只能静态推演，未构造跨年数据实测 |

---

## 8. 总评

原清单的**技术判断基本准确**，指到的行号与代码都能对上，18 条里 17 条成立。有三处表述需要更正（§3.1 的"误用"、§3.2 的"dimensions 同理"、§3.4 的"跨期偷看"性质），但不影响结论。

**修复必要性：有，而且分两档。**

- **不修就会坏**：P0-5.1（31 天后停更）、P0-5.3（线上已 500）、P0-5.2（跨年后榜单翻倍）。这三条与"研究结论对不对"无关，纯工程债，必须清。
- **不修会让结论站不住**：P0-2.1（滑点量纲）+ P0-1.3（负现金杠杆）直接影响 P7"个股载体不如板指"的判断。这条结论目前是靠 0.17pp 的差距撑着的，而那个差距小于费率错误的量级。**在修好并重跑之前，P7 关于个股载体的结论应视为"待定"。**
- **其余**（EP 笔误、金额量纲、复权 ffill、映射去重）属于"用户能看到错数"，成本低、收益直接，建议随第 1、3 批清掉。
