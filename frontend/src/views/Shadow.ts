/** 模块 4：影子运行账本与风险汇总。 */
import { computed, defineComponent, onMounted, ref } from "vue";
import { api } from "../api";
import type { EtfRow, StockRow } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import { moneyFromQian, pct, score } from "../lib/format";

export default defineComponent({
  name: "ShadowView",
  components: { DataTable },
  setup() {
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
        const [led, boards, etfs, stocks] = await Promise.all([
          api.shadow(),
          api.boards({ caliber: "csi_exact", sort: "crowding_pct", order: "desc", limit: 8 }),
          api.etfs({ sort: "premium", order: "desc", limit: 8 }),
          api.stocks({ risk: "1", sort: "amt_pct", order: "desc", limit: 8 }),
        ]);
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
    const etfKey = (r: Record<string, unknown>) => `${r.etf_code ?? ""}@${r.board_id ?? ""}`;
    const stockKey = (r: Record<string, unknown>) => `${r.board_id ?? ""}@${r.ts_code ?? ""}`;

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

    return { ledger, totalDays, note, error, hotBoards, richEtfs, riskStocks,
             ledgerColumns, hotColumns, etfColumns, stockColumns, empty, pct,
             ledgerKey, etfKey, stockKey };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>影子运行与风险汇总</h1>
          <p class="sub">只增不改地冻结每日状态，为 2027 年起干净样本外积累现场；不参与任何历史统计</p>
        </div>
        <div class="head-meta">
          <span>已冻结 {{ totalDays }} 个交易日</span>
          <span class="tag tag-shadow">SHADOW_LIVE</span>
        </div>
      </header>

      <div v-if="error" class="panel danger">{{ error }}</div>

      <div class="panel">
        <h2>冻结账本</h2>
        <p class="hint-line">{{ note }}</p>
        <div v-if="empty" class="callout">
          尚未产生冻结记录。调度脚本 <code>scripts/schedule_daily.py --p8</code> 运行后会自动追加，
          同一交易日重复运行不会写入第二条（幂等）。
        </div>
        <DataTable v-else :columns="ledgerColumns" :rows="ledger" :row-key="ledgerKey" max-height="360px" />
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
          <p class="hint-line">仅列 P1 已落盘 PIT 字段触发者：ST / 预亏 / 扣非为负 / 高负债 / 经营现金流为负。</p>
          <DataTable :columns="stockColumns" :rows="riskStocks" :row-key="stockKey" />
        </div>
      </div>
    </section>
  `,
});
