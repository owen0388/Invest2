/** 模块 2-1：板块全榜（三维状态分位，非黑盒综合分）。 */
import { defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { BoardRow } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import { navigate } from "../lib/router";
import { pct, score, scoreTone, valueTone, zoneTone } from "../lib/format";

export default defineComponent({
  name: "BoardsView",
  components: { DataTable },
  setup() {
    const rows = ref<BoardRow[]>([]);
    const total = ref(0);
    const error = ref("");
    const loading = ref(false);
    const caliber = ref("csi_exact");
    const level = ref("L1");
    const zone = ref("");
    const sort = ref("strength_pct");
    const order = ref("desc");

    let ac: AbortController | null = null;
    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      const ctrl = ac;
      loading.value = true;
      error.value = "";
      try {
        const res = await api.boards({
          caliber: caliber.value, level: level.value, zone: zone.value || undefined,
          sort: sort.value, order: order.value, limit: 200,
        }, ctrl.signal);
        rows.value = res.rows;
        total.value = res.total;
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      } finally {
        if (ac === ctrl) loading.value = false;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch([caliber, level, zone, sort, order], load);

    const columns: Column[] = [
      { key: "board_name", label: "板块", width: "150px" },
      {
        key: "strength_pct", label: "强度分位", align: "right",
        hint: "W-buffer 复合强度在当前层级内的状态分位（0–100）",
        format: (r) => score(r.strength_pct as number), tone: (r) => scoreTone(r.strength_pct as number),
      },
      {
        key: "trend20_pct", label: "20日趋势", align: "right",
        format: (r) => score(r.trend20_pct as number), tone: (r) => scoreTone(r.trend20_pct as number),
      },
      {
        key: "trend60_pct", label: "60日趋势", align: "right",
        format: (r) => score(r.trend60_pct as number), tone: (r) => scoreTone(r.trend60_pct as number),
      },
      {
        key: "breadth_pct", label: "广度", align: "right",
        format: (r) => score(r.breadth_pct as number), tone: (r) => scoreTone(r.breadth_pct as number),
      },
      {
        key: "crowding_pct", label: "拥挤度", align: "right",
        hint: "成交额占比的横截面分位；越高越拥挤",
        format: (r) => score(r.crowding_pct as number), tone: (r) => scoreTone(r.crowding_pct as number),
      },
      {
        key: "turn_pct", label: "换手分位", align: "right",
        format: (r) => score(r.turn_pct as number), tone: (r) => scoreTone(r.turn_pct as number),
      },
      {
        key: "valuation_pct", label: "估值分位", align: "right",
        hint: "PB 中位数的横截面分位；越高越贵（P6 口径：PB 为主）",
        format: (r) => score(r.valuation_pct as number), tone: (r) => valueTone(r.valuation_pct as number),
      },
      { key: "pool_rank", label: "W-buffer", align: "right", format: (r) => `#${r.pool_rank ?? "–"}` },
      { key: "zone_status", label: "区间状态", format: (r) => String(r.zone_status), tone: (r) => zoneTone(String(r.zone_status)) },
      {
        key: "weeks_in_pool", label: "在池周", align: "right",
        format: (r) => (r.weeks_in_pool === null || r.weeks_in_pool === undefined ? "–" : String(Math.round(Number(r.weeks_in_pool)))),
      },
      {
        key: "etf_code", label: "载体",
        format: (r) => (r.executable ? String(r.etf_code) : "不可执行"),
        tone: (r) => (r.executable ? "ok" : "muted-cell"),
      },
    ];

    return { rows, total, error, loading, caliber, level, zone, sort, order, columns, load, pct, navigate };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>板块全榜</h1>
          <p class="sub">三维独立状态分位（强弱 / 风险拥挤 / 估值与载体）· 不对口跨口径混排、不合成综合分</p>
        </div>
        <div class="head-meta"><span>共 {{ total }} 个板块</span></div>
      </header>

      <div class="filters">
        <label>口径
          <select v-model="caliber">
            <option value="csi_exact">中证精确 csi_exact</option>
            <option value="sw_upper_bound">申万上界 sw_upper_bound</option>
          </select>
        </label>
        <label>层级
          <select v-model="level">
            <option value="L1">L1</option>
            <option value="L2">L2</option>
          </select>
        </label>
        <label>区间
          <select v-model="zone">
            <option value="">全部</option>
            <option value="Top2 进场区">Top2 进场区</option>
            <option value="持仓区">持仓区</option>
            <option value="Top5 出场区">Top5 出场区</option>
            <option value="观望">观望</option>
          </select>
        </label>
        <label>排序
          <select v-model="sort">
            <option value="strength_pct">强度分位</option>
            <option value="trend20_pct">20日趋势</option>
            <option value="crowding_pct">拥挤度</option>
            <option value="valuation_pct">估值分位</option>
            <option value="pool_rank">W-buffer 排名</option>
          </select>
        </label>
        <label>方向
          <select v-model="order">
            <option value="desc">降序</option>
            <option value="asc">升序</option>
          </select>
        </label>
        <button class="btn" @click="load" :disabled="loading">{{ loading ? '加载中…' : '刷新' }}</button>
      </div>

      <div class="panel">
        <p class="hint-line">表头 0–100 均为<strong>状态分位（0–100），非预测收益</strong>；点击行进入板块详情。</p>
        <div v-if="error" class="danger">{{ error }}</div>
        <DataTable :columns="columns" :rows="rows" row-key="board_id" clickable
                   @row-click="(id) => navigate('board', String(id))" />
      </div>
    </section>
  `,
});
