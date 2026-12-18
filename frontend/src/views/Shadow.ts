/** 模块 4：主力策略前瞻活体账本（双轨去重 + 买卖单边显式成本）与板块影子账本、风险汇总。 */
import { computed, defineComponent, onMounted, ref } from "vue";
import { api } from "../api";
import type { EtfRow, StockRow, StrategyShadowResp } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import { moneyFromQian, pct, score } from "../lib/format";
import { navigate } from "../lib/router";

export default defineComponent({
  name: "ShadowView",
  components: { DataTable },
  setup() {
    const stratShadow = ref<StrategyShadowResp | null>(null);
    const ledger = ref<Record<string, unknown>[]>([]);
    const totalDays = ref(0);
    const note = ref("");
    const error = ref("");
    const hotBoards = ref<Record<string, unknown>[]>([]);
    const richEtfs = ref<EtfRow[]>([]);
    const riskStocks = ref<StockRow[]>([]);

    async function load() {
      error.value = "";
      try {
        const [ss, led, boards, etfs, stocks] = await Promise.all([
          api.shadowStrategies(120),
          api.shadow(),
          api.boards({ caliber: "csi_exact", sort: "crowding_pct", order: "desc", limit: 8 }),
          api.etfs({ sort: "premium", order: "desc", limit: 8 }),
          api.stocks({ risk: "1", sort: "amt_pct", order: "desc", limit: 8 }),
        ]);
        stratShadow.value = ss;
        ledger.value = led.rows;
        totalDays.value = led.total;
        note.value = led.note ?? "";
        hotBoards.value = boards.rows as unknown as Record<string, unknown>[];
        richEtfs.value = etfs.rows;
        riskStocks.value = stocks.rows;
      } catch (e) {
        error.value = (e as Error).message;
      }
    }
    onMounted(load);

    const ledgerKey = (r: Record<string, unknown>) => `${r.trade_date ?? ""}@${r.board_id ?? ""}`;
    const stratKey = (r: Record<string, unknown>) => `${r.signal_date ?? ""}@${r.strategy_code ?? ""}@${r.ts_code ?? ""}`;
    const etfKey = (r: Record<string, unknown>) => `${r.etf_code ?? ""}@${r.board_id ?? ""}`;
    const stockKey = (r: Record<string, unknown>) => `${r.board_id ?? ""}@${r.ts_code ?? ""}`;

    function fmtCellRet(v: unknown): string {
      if (v === null || v === undefined || !Number.isFinite(Number(v))) return "待到期";
      const p = Number(v) * 100;
      return `${p >= 0 ? "+" : ""}${p.toFixed(2)}%`;
    }

    function fmtHorizonStat(st: { n: number; win: number | null; med: number | null } | undefined): string {
      if (!st || !st.n) return "积累中";
      const w = st.win !== null ? `${(st.win * 100).toFixed(1)}%` : "–";
      const m = st.med !== null ? `${st.med >= 0 ? "+" : ""}${(st.med * 100).toFixed(2)}%` : "–";
      return `胜 ${w} · 中位 ${m} (${st.n}笔)`;
    }

    const stratRowColumns: Column[] = [
      { key: "signal_date", label: "信号日" },
      { key: "strategy_label", label: "主力策略" },
      { key: "stock_name", label: "标的" },
      { key: "ts_code", label: "代码" },
      {
        key: "is_dedup_entry",
        label: "双轨标记",
        format: (r) => (r.is_dedup_entry ? `★ 独立入场(第${r.streak_day ?? 1}天)` : `冷却内重复(第${r.streak_day ?? 1}天)`),
      },
      {
        key: "ret5_at_signal",
        label: "触发时5日",
        align: "right",
        format: (r) => (r.ret5_at_signal === null || r.ret5_at_signal === undefined ? "–" : pct(r.ret5_at_signal as number)),
      },
      {
        key: "entry_date",
        label: "T+1开盘日",
        format: (r) => String(r.entry_date ?? "待次日开盘"),
      },
      {
        key: "net_ret_5d",
        label: "T+5净收",
        align: "right",
        format: (r) => fmtCellRet(r.net_ret_5d),
      },
      {
        key: "net_ret_20d",
        label: "T+20净收",
        align: "right",
        format: (r) => fmtCellRet(r.net_ret_20d),
      },
      {
        key: "net_ret_60d",
        label: "T+60净收",
        align: "right",
        format: (r) => fmtCellRet(r.net_ret_60d),
      },
    ];

    const ledgerColumns: Column[] = [
      { key: "trade_date", label: "冻结日" },
      { key: "board_name", label: "板块" },
      { key: "zone_status", label: "区间" },
      { key: "pool_rank", label: "排名", align: "right" },
      { key: "weeks_in_pool", label: "在池周", align: "right" },
      { key: "etf_code", label: "映射 ETF", format: (r) => String(r.etf_code ?? "—") },
      { key: "segment", label: "标签" },
      { key: "frozen_at", label: "冻结时刻" },
    ];

    const hotColumns: Column[] = [
      { key: "board_name", label: "板块" },
      { key: "crowding_pct", label: "拥挤分位", align: "right", format: (r) => score(r.crowding_pct as number) },
      { key: "turn_pct", label: "换手分位", align: "right", format: (r) => score(r.turn_pct as number) },
      { key: "strength_pct", label: "强度分位", align: "right", format: (r) => score(r.strength_pct as number) },
    ];

    const etfColumns: Column[] = [
      { key: "etf_code", label: "ETF" },
      { key: "board_name", label: "板块" },
      { key: "premium", label: "折溢价", align: "right", format: (r) => pct(r.premium as number, 2) },
      { key: "amt20", label: "20日均额", align: "right", format: (r) => moneyFromQian(r.amt20 as number) },
    ];

    const stockColumns: Column[] = [
      { key: "ts_code", label: "代码" },
      { key: "name", label: "名称" },
      { key: "risk_tags", label: "排雷原因" },
      { key: "ret20", label: "20日", align: "right", format: (r) => pct(r.ret20 as number) },
    ];

    const empty = computed(() => ledger.value.length === 0);

    function onStratRowClick(r: Record<string, unknown>) {
      const code = String(r.ts_code ?? "");
      if (code) navigate("company", code);
    }

    return {
      stratShadow, ledger, totalDays, note, error, hotBoards, richEtfs, riskStocks,
      stratRowColumns, ledgerColumns, hotColumns, etfColumns, stockColumns, empty, pct,
      ledgerKey, stratKey, etfKey, stockKey, fmtHorizonStat, onStratRowClick,
    };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>前瞻活体影子账本与风险汇总</h1>
          <p class="sub">
            冻结版本 · 只增不改地记录每日真实触发信号，到期按 T+1 真实开盘价与买卖单边显式成本回填净收益，积累 100% 干净样本外实盘证据
          </p>
        </div>
        <div class="head-meta">
          <span v-if="stratShadow">策略版本 {{ stratShadow.version }}</span>
          <span v-if="stratShadow">已冻结 {{ stratShadow.days }} 日（独立 {{ stratShadow.dedup_total }} / 原始 {{ stratShadow.raw_total }}）</span>
          <span class="tag tag-shadow">SHADOW_LIVE</span>
        </div>
      </header>

      <div v-if="error" class="panel danger">{{ error }}</div>

      <!-- 主力策略前瞻活体账本（双轨去重 + 买卖单边成本） -->
      <div class="panel" v-if="stratShadow">
        <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:6px;">
          <h2 style="margin:0;">主力策略前瞻活体账本（黄金冰点 Pro · 商品周期 4 信号 · 高股息买阴）</h2>
          <span class="muted" style="font-size:12px;">
            去重规则：同策略同股 {{ stratShadow.cooldown_days }} 交易日冷却窗（保留全部原始触发并标记独立入场） ｜
            成本口径：买入 0.106%（佣万2.5+过户万0.1+滑点8bps）· 卖出 0.156%（含印花税万5）
          </span>
        </div>

        <div v-if="stratShadow.by_strategy && stratShadow.by_strategy.length" class="table-wrap" style="margin-bottom:12px;">
          <table class="data-table">
            <thead>
              <tr>
                <th>主力策略</th>
                <th class="num">原始触发</th>
                <th class="num">20日去重独立事件</th>
                <th>T+5 实盘净收</th>
                <th>T+20 实盘净收</th>
                <th>T+60 实盘净收</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in stratShadow.by_strategy" :key="s.strategy_code">
                <td><strong>{{ s.strategy_label }}</strong></td>
                <td class="num">{{ s.raw_triggers }}</td>
                <td class="num"><strong>{{ s.dedup_entries }}</strong></td>
                <td>{{ fmtHorizonStat(s.d5) }}</td>
                <td>{{ fmtHorizonStat(s.d20) }}</td>
                <td>{{ fmtHorizonStat(s.d60) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="!stratShadow.rows.length" class="callout">
          主力策略前瞻活体账本已就绪，将在今日收盘快照冻结时自动落盘第 1 批信号（幂等不重复）。
        </div>
        <DataTable v-else :columns="stratRowColumns" :rows="stratShadow.rows" :row-key="stratKey" max-height="360px" @row-click="onStratRowClick" />
      </div>

      <div class="panel">
        <h2>板块状态冻结账本</h2>
        <p class="hint-line">{{ note }}</p>
        <div v-if="empty" class="callout">
          尚未产生冻结记录。调度脚本 <code>scripts/schedule_daily.py --p8</code> 运行后会自动追加，
          同一交易日重复运行不会写入第二条（幂等）。
        </div>
        <DataTable v-else :columns="ledgerColumns" :rows="ledger" :row-key="ledgerKey" max-height="320px" />
      </div>

      <div class="risk-grid">
        <div class="panel">
          <h2>追涨过热板块</h2>
          <p class="hint-line">按成交额占比分位排序，仅提示拥挤，不代表看空。</p>
          <DataTable :columns="hotColumns" :rows="hotBoards" row-key="board_id" />
        </div>
        <div class="panel">
          <h2>高溢价 / 折价 ETF</h2>
          <p class="hint-line">折溢价 = 收盘价 / 单位净值 − 1；极端溢价意味着买入即承担回归风险。</p>
          <DataTable :columns="etfColumns" :rows="richEtfs" :row-key="etfKey" />
        </div>
        <div class="panel">
          <h2>财报排雷个股</h2>
          <p class="hint-line">只列当日触发硬排雷标签的样本，不作推荐。</p>
          <DataTable :columns="stockColumns" :rows="riskStocks" :row-key="stockKey" />
        </div>
      </div>
    </section>
  `,
});
