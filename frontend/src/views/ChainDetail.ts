/** 单条产业链地图：上游 → 中游 → 下游拓扑关系与传导监控。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { ChainDetailResp, ChainNodeRow } from "../api";
import EmpiricalCard from "../components/EmpiricalCard";
import LineChart from "../components/LineChart";
import { goBack, navigate } from "../lib/router";
import { pct } from "../lib/format";

const ZONE_TONE: Record<string, string> = {
  风险预警区: "zone-risk",
  右侧机会区: "zone-right",
  左侧击球区: "zone-left",
  临界观察区: "zone-edge",
  趋势持有区: "zone-trend",
  常态观望: "zone-normal",
};

export default defineComponent({
  name: "ChainDetailView",
  components: { EmpiricalCard, LineChart },
  props: { chainId: { type: String, required: true } },
  setup(props) {
    const data = ref<ChainDetailResp | null>(null);
    const error = ref("");
    const days = ref(250);
    const selectedDate = ref("");
    const dayOptions = [
      { d: 60, label: "近 60 日" },
      { d: 120, label: "近 120 日" },
      { d: 250, label: "近 1 年" },
      { d: 500, label: "近 2 年" },
      { d: 750, label: "近 3 年" },
    ];
    let ac: AbortController | null = null;

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        data.value = await api.chainDetail(props.chainId, days.value, ac.signal);
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch([() => props.chainId, days], load);

    const trendLabels = computed(() => (data.value?.trend ?? []).map((p) => p.trade_date));
    const trendSeries = computed(() => {
      const t = data.value?.trend ?? [];
      return [
        { name: "产业链等权净值", color: "#1f6feb", points: t.map((p) => p.close ?? null) },
        { name: "MA20", color: "#d97706", points: t.map((p) => p.ma20 ?? null) },
        { name: "MA60", color: "#059669", points: t.map((p) => p.ma60 ?? null) },
      ];
    });
    const breadthSeries = computed(() => {
      const t = data.value?.trend ?? [];
      return [
        { name: "站上 MA20 成分占比", color: "#7c3aed", points: t.map((p) => p.above_ma20_ratio ?? null) },
      ];
    });

    function openNode(node: ChainNodeRow) {
      navigate("node", `${props.chainId}:${node.node_id}`);
    }
    function pct0(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return `${(v * 100).toFixed(0)}%`;
    }
    function retCls(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "";
      return v >= 0 ? "up" : "down";
    }
    function zoneCls(z: string | undefined): string {
      return ZONE_TONE[z || ""] || "zone-normal";
    }
    const fmtIdx = (v: number) => (Number.isFinite(v) ? v.toFixed(1) : "–");
    const fmtPct = (v: number) => (Number.isFinite(v) ? `${(v * 100).toFixed(1)}%` : "–");
    function onSelectDate(d: string) {
      selectedDate.value = d;
    }
    function resetDate() {
      selectedDate.value = "";
    }
    const empMap = computed(() => {
      const m: Record<string, import("../api").EmpiricalCardData> = {};
      for (const row of data.value?.empirical_history ?? []) m[row.trade_date] = row;
      return m;
    });
    const activeEmpirical = computed(() => {
      if (selectedDate.value && empMap.value[selectedDate.value]) {
        return empMap.value[selectedDate.value];
      }
      return data.value?.empirical ?? null;
    });
    const activeEmpiricalDate = computed(() => {
      if (selectedDate.value && empMap.value[selectedDate.value]) return selectedDate.value;
      return data.value?.anchor_date ?? "";
    });
    const isHistorical = computed(
      () => Boolean(selectedDate.value && data.value && selectedDate.value !== data.value.anchor_date),
    );

    return {
      data, error, days, dayOptions, trendLabels, trendSeries, breadthSeries,
      selectedDate, onSelectDate, resetDate, activeEmpirical, activeEmpiricalDate, isHistorical,
      openNode, goBack, pct, pct0, retCls, zoneCls, fmtIdx, fmtPct,
    };
  },
  template: `
    <section class="page">
      <div>
        <button type="button" class="btn ghost" @click="goBack('chains')">← 返回上一页</button>
      </div>
      <div v-if="error" class="panel danger">加载失败：{{ error }}</div>
      <template v-if="data">
        <header class="page-head">
          <div>
            <h1>{{ data.chain.chain_name }}</h1>
            <p class="sub">{{ data.chain.summary }}</p>
          </div>
          <div class="head-meta">
            <span>锚点 {{ data.anchor_date }}</span>
            <span :class="retCls(data.chain.ret20)">20日 {{ pct(data.chain.ret20) }}</span>
            <span>广度 {{ pct0(data.chain.above_ma20_ratio) }}</span>
            <span class="zone-pill" :class="zoneCls(data.chain.zone_label)">{{ data.chain.zone_label }}</span>
          </div>
        </header>

        <EmpiricalCard v-if="activeEmpirical" :empirical="activeEmpirical" mode="chain"
                       :active-date="activeEmpiricalDate" :is-historical="isHistorical" @reset-date="resetDate" />

        <div class="panel">
          <h2>产业链上下游地图（点击任意细分环节进入详情与核心公司）</h2>
          <div class="chain-flow-hint" v-if="data.edges.length">
            传导链路：
            <span v-for="(e, idx) in data.edges" :key="idx" class="pill" style="margin-right:6px;">
              {{ e.from_name }} → {{ e.to_name }}
            </span>
          </div>
          <div class="chain-stages">
            <div v-for="st in data.stages" :key="st.stage" class="chain-stage-col">
              <div class="chain-stage-head">
                <strong>{{ st.label }}</strong>
                <span class="muted">{{ st.nodes.length }} 个环节</span>
              </div>
              <div v-if="!st.nodes.length" class="empty-note">该层无独立节点</div>
              <article v-for="n in st.nodes" :key="n.node_id"
                       class="cockpit-card" :class="zoneCls(n.zone_label)"
                       style="margin-top:8px;" @click="openNode(n)">
                <header class="card-head">
                  <div class="card-title">
                    <strong>{{ n.node_name }}</strong>
                    <span class="badge-lv">{{ n.stock_count }} 股</span>
                  </div>
                  <span class="zone-pill" :class="zoneCls(n.zone_label)">{{ n.zone_label }}</span>
                </header>
                <p class="muted" style="margin:2px 0;">{{ n.logic }}</p>
                <div class="bl-metrics">
                  <span class="pill" :class="retCls(n.ret5)">5日 {{ pct(n.ret5) }}</span>
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                  <span class="pill" :class="retCls(n.ret60)">60日 {{ pct(n.ret60) }}</span>
                  <span class="pill">广度 {{ pct0(n.above_ma20_ratio) }}</span>
                  <span class="pill">PB分位 {{ pct0(n.q_pb) }}</span>
                  <span class="pill">拥挤 {{ pct0(n.q_amt_share) }}</span>
                  <span v-if="n.empirical_score !== null && n.empirical_score !== undefined" class="pill">
                    实证 Q{{ n.empirical_quintile }} ({{ n.empirical_score.toFixed(0) }}) ·
                    {{ n.empirical_gate === 'PASS' ? '放行' : n.empirical_gate === 'VETO' ? '红牌' : '警示' }}
                    <template v-if="n.empirical_rr_60d"> · 盈亏比 {{ n.empirical_rr_60d.toFixed(2) }}:1</template>
                  </span>
                </div>
                <div class="bar-row">
                  <span class="bar-label">机会度</span>
                  <div class="bar"><div class="bar-fill opp" :style="{ width: n.opportunity_readiness + '%' }"></div></div>
                  <span class="bar-val">{{ n.opportunity_readiness.toFixed(0) }}%</span>
                </div>
                <div class="bar-row">
                  <span class="bar-label">风险度</span>
                  <div class="bar"><div class="bar-fill risk" :style="{ width: n.risk_level + '%' }"></div></div>
                  <span class="bar-val">{{ n.risk_level.toFixed(0) }}%</span>
                </div>
                <div v-if="n.transmission_note" class="say wait"><span>传导</span>{{ n.transmission_note }}</div>
              </article>
            </div>
          </div>
        </div>

        <div class="panel">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <h2 style="margin:0;">整条产业链等权净值与均线（后复权 · 100 起步）</h2>
            <div class="win-tabs">
              <button v-for="opt in dayOptions" :key="opt.d" type="button" class="btn"
                      :class="days === opt.d ? 'active' : 'ghost'" @click="days = opt.d">{{ opt.label }}</button>
            </div>
          </div>
          <LineChart :labels="trendLabels" :series="trendSeries" :height="260"
                     :value-format="fmtIdx" sync-group="chain-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
          <p class="muted">点击图表任意位置可定位至当天并回看上方 7 年实证分位与赔率；支持滚轮缩放、拖拽平移及双图同步联动。</p>
        </div>

        <div class="panel">
          <h2>产业链内部广度走势</h2>
          <LineChart :labels="trendLabels" :series="breadthSeries" :height="200"
                     :value-format="fmtPct" sync-group="chain-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
        </div>
      </template>
      <div v-else-if="!error" class="muted">加载中…</div>
    </section>
  `,
});
