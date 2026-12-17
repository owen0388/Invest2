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

    const hoveredNodeId = ref("");
    const hoveredEdgeKey = ref("");

    const allNodesMap = computed(() => {
      const m: Record<string, ChainNodeRow> = {};
      for (const st of data.value?.stages ?? []) {
        for (const n of st.nodes) m[n.node_id] = n;
      }
      return m;
    });

    const stageSummary = computed(() => {
      const stages = data.value?.stages ?? [];
      return stages.map((st, idx) => {
        const rets = st.nodes.map((n) => n.ret20).filter((v): v is number => v !== null && v !== undefined && Number.isFinite(v));
        const avg20 = rets.length ? rets.reduce((a, b) => a + b, 0) / rets.length : null;
        return {
          stage: st.stage,
          step: idx + 1,
          label: st.label,
          count: st.nodes.length,
          avg20,
        };
      });
    });

    const enrichedEdges = computed(() => {
      const edges = data.value?.edges ?? [];
      const nmap = allNodesMap.value;
      return edges.map((e, idx) => {
        const fromN = nmap[e.from];
        const toN = nmap[e.to];
        const rFrom = fromN?.ret20 ?? null;
        const rTo = toN?.ret20 ?? null;
        const gap = rFrom !== null && rTo !== null ? rFrom - rTo : null;
        let statusLabel = "同步演进";
        let statusTone = "neutral";
        if (gap !== null && gap >= 0.06 && (rFrom ?? 0) >= 0.05) {
          statusLabel = `上游领先 +${(gap * 100).toFixed(1)}pp · 传导补涨窗口`;
          statusTone = "hot";
        } else if (gap !== null && gap <= -0.06 && (rTo ?? 0) >= 0.05) {
          statusLabel = `下游领涨 +${((-gap) * 100).toFixed(1)}pp · 拉动上游`;
          statusTone = "pull";
        } else if ((rFrom ?? 0) > 0.03 && (rTo ?? 0) > 0.03) {
          statusLabel = "上下游共振走强";
          statusTone = "sync";
        }
        return {
          key: `${e.from}->${e.to}:${idx}`,
          from: e.from,
          to: e.to,
          from_name: e.from_name,
          to_name: e.to_name,
          fromRet20: rFrom,
          toRet20: rTo,
          statusLabel,
          statusTone,
        };
      });
    });

    const nodeLinksMap = computed(() => {
      const up: Record<string, string[]> = {};
      const down: Record<string, string[]> = {};
      for (const e of data.value?.edges ?? []) {
        (down[e.from] ||= []).push(e.to_name);
        (up[e.to] ||= []).push(e.from_name);
      }
      return { up, down };
    });

    const linkedNodeIds = computed(() => {
      const s = new Set<string>();
      const edges = data.value?.edges ?? [];
      if (hoveredEdgeKey.value) {
        const hit = enrichedEdges.value.find((e) => e.key === hoveredEdgeKey.value);
        if (hit) {
          s.add(hit.from);
          s.add(hit.to);
        }
        return s;
      }
      const nid = hoveredNodeId.value;
      if (!nid) return s;
      s.add(nid);
      for (const e of edges) {
        if (e.from === nid) s.add(e.to);
        if (e.to === nid) s.add(e.from);
      }
      return s;
    });

    function isNodeHighlighted(nodeId: string): boolean {
      return linkedNodeIds.value.size > 0 && linkedNodeIds.value.has(nodeId);
    }
    function isNodeDimmed(nodeId: string): boolean {
      return linkedNodeIds.value.size > 0 && !linkedNodeIds.value.has(nodeId);
    }
    function openNodeById(nodeId: string) {
      navigate("node", `${props.chainId}:${nodeId}`);
    }
    function stageClass(stage: string): string {
      if (stage === "upstream") return "stage-upstream";
      if (stage === "midstream") return "stage-midstream";
      return "stage-downstream";
    }
    function stageTag(stage: string): string {
      if (stage === "upstream") return "① 上游源头";
      if (stage === "midstream") return "② 中游制造";
      return "③ 下游应用";
    }
    function stageAvgText(stage: string): string {
      const hit = stageSummary.value.find((x) => x.stage === stage);
      if (!hit || hit.avg20 === null) return "20日均 –";
      const p = hit.avg20 * 100;
      return `20日均 ${p >= 0 ? "+" : ""}${p.toFixed(1)}%`;
    }

    return {
      data, error, days, dayOptions, trendLabels, trendSeries, breadthSeries,
      selectedDate, onSelectDate, resetDate, activeEmpirical, activeEmpiricalDate, isHistorical,
      hoveredNodeId, hoveredEdgeKey, stageSummary, enrichedEdges, nodeLinksMap,
      isNodeHighlighted, isNodeDimmed, openNode, openNodeById, stageClass, stageTag, stageAvgText,
      goBack, pct, pct0, retCls, zoneCls, fmtIdx, fmtPct,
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
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
            <h2 style="margin:0;">产业链上下游地图 &amp; 传导视图（悬停节点/链路高亮传导路径 · 点击直达环节详情）</h2>
            <div style="display:flex;align-items:center;gap:6px;font-size:11.5px;">
              <span class="stage-legend leg-up">① 上游 · 材料/设备</span>
              <span class="muted">➔</span>
              <span class="stage-legend leg-mid">② 中游 · 制造/模组</span>
              <span class="muted">➔</span>
              <span class="stage-legend leg-down">③ 下游 · 整机/应用</span>
            </div>
          </div>

          <div class="chain-macro-flow" v-if="stageSummary.length">
            <template v-for="(s, idx) in stageSummary" :key="s.stage">
              <div class="cmf-step" :class="stageClass(s.stage)">
                <span class="cmf-badge">{{ stageTag(s.stage) }}</span>
                <span class="cmf-count">{{ s.count }} 环节</span>
                <strong :class="retCls(s.avg20)">{{ stageAvgText(s.stage) }}</strong>
              </div>
              <div v-if="idx < stageSummary.length - 1" class="cmf-arrow">━━━▶</div>
            </template>
          </div>

          <div class="chain-trans-board" v-if="enrichedEdges.length">
            <div class="ctb-title">🔀 景气传导链路（悬停高亮对应上下游卡片）</div>
            <div class="ctb-list">
              <div v-for="e in enrichedEdges" :key="e.key"
                   class="ctb-edge" :class="['tone-' + e.statusTone, { active: hoveredEdgeKey === e.key }]"
                   @mouseenter="hoveredEdgeKey = e.key"
                   @mouseleave="hoveredEdgeKey = ''">
                <button type="button" class="ctb-node" @click="openNodeById(e.from)">
                  {{ e.from_name }} <span :class="retCls(e.fromRet20)">{{ pct(e.fromRet20) }}</span>
                </button>
                <span class="ctb-arrow-pill">
                  ━━ {{ e.statusLabel }} ━━▶
                </span>
                <button type="button" class="ctb-node" @click="openNodeById(e.to)">
                  {{ e.to_name }} <span :class="retCls(e.toRet20)">{{ pct(e.toRet20) }}</span>
                </button>
              </div>
            </div>
          </div>

          <div class="chain-stages">
            <div v-for="st in data.stages" :key="st.stage" class="chain-stage-col" :class="stageClass(st.stage)">
              <div class="chain-stage-head">
                <div style="display:flex;align-items:center;gap:7px;">
                  <span class="stage-pill">{{ stageTag(st.stage) }}</span>
                  <strong>{{ st.label }}</strong>
                </div>
                <span class="stage-meta">{{ st.nodes.length }} 环节 · {{ stageAvgText(st.stage) }}</span>
              </div>
              <div v-if="!st.nodes.length" class="empty-note">该层无独立节点</div>
              <article v-for="n in st.nodes" :key="n.node_id"
                       class="cockpit-card"
                       :class="[zoneCls(n.zone_label), { 'is-linked': isNodeHighlighted(n.node_id), 'is-dimmed': isNodeDimmed(n.node_id) }]"
                       style="margin-top:10px;"
                       @mouseenter="hoveredNodeId = n.node_id"
                       @mouseleave="hoveredNodeId = ''"
                       @click="openNode(n)">
                <header class="card-head">
                  <div class="card-title">
                    <strong>{{ n.node_name }}</strong>
                    <span class="badge-lv">{{ n.stock_count }} 股</span>
                  </div>
                  <span class="zone-pill" :class="zoneCls(n.zone_label)">{{ n.zone_label }}</span>
                </header>
                <div v-if="(nodeLinksMap.up[n.node_id] && nodeLinksMap.up[n.node_id].length) || (nodeLinksMap.down[n.node_id] && nodeLinksMap.down[n.node_id].length)"
                     class="node-flow-chips">
                  <span v-if="nodeLinksMap.up[n.node_id] && nodeLinksMap.up[n.node_id].length" class="nfc-up">
                    ← 上游：{{ nodeLinksMap.up[n.node_id].join(' / ') }}
                  </span>
                  <span v-if="nodeLinksMap.down[n.node_id] && nodeLinksMap.down[n.node_id].length" class="nfc-down">
                    下游传导：{{ nodeLinksMap.down[n.node_id].join(' / ') }} →
                  </span>
                </div>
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
