/** 细分环节详情页：供需逻辑、5+4 灯牌、上下游跳转、净值走势与核心受益股明细。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { ChainNodeDetailResp, ChainNodeRow } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import EmpiricalCard from "../components/EmpiricalCard";
import LineChart from "../components/LineChart";
import { goBack, navigate } from "../lib/router";
import { moneyFromQian, moneyFromWan, num, pct } from "../lib/format";

const ZONE_TONE: Record<string, string> = {
  风险预警区: "zone-risk",
  右侧机会区: "zone-right",
  左侧击球区: "zone-left",
  临界观察区: "zone-edge",
  趋势持有区: "zone-trend",
  常态观望: "zone-normal",
};

export default defineComponent({
  name: "NodeDetailView",
  components: { DataTable, EmpiricalCard, LineChart },
  props: { nodeKey: { type: String, required: true } },
  setup(props) {
    const data = ref<ChainNodeDetailResp | null>(null);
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

    const parsed = computed(() => {
      const [cid = "", nid = ""] = props.nodeKey.split(":");
      return { chainId: cid, nodeId: nid };
    });

    async function load() {
      const { chainId, nodeId } = parsed.value;
      if (!chainId || !nodeId) return;
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        data.value = await api.chainNodeDetail(chainId, nodeId, days.value, ac.signal);
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch([() => props.nodeKey, days], load);

    const trendLabels = computed(() => (data.value?.trend ?? []).map((p) => p.trade_date));
    const trendSeries = computed(() => {
      const t = data.value?.trend ?? [];
      return [
        { name: "环节等权净值", color: "#1f6feb", points: t.map((p) => p.close ?? null) },
        { name: "MA20", color: "#d97706", points: t.map((p) => p.ma20 ?? null) },
        { name: "MA60", color: "#059669", points: t.map((p) => p.ma60 ?? null) },
      ];
    });
    const breadthSeries = computed(() => {
      const t = data.value?.trend ?? [];
      return [
        { name: "站上 MA20 占比", color: "#7c3aed", points: t.map((p) => p.above_ma20_ratio ?? null) },
      ];
    });

    const COND_LABELS: [keyof ChainNodeRow, string][] = [
      ["cond_val_low", "赔率安全垫"],
      ["cond_crowd_low", "筹码冷清出清"],
      ["cond_trend_turn", "趋势弱转强"],
      ["cond_breadth_up", "内部广度扩散"],
      ["cond_flow_ok", "资金未背离"],
    ];
    const FLAG_LABELS: [keyof ChainNodeRow, string][] = [
      ["flag_crowd_high", "极度拥挤"],
      ["flag_accel_high", "加速赶顶"],
      ["flag_breadth_div", "指数广度顶背离"],
      ["flag_leader_drop", "龙头反杀 / 资金派发"],
    ];

    const ckMap = computed(() => {
      const m: Record<string, import("../api").CockpitHistoryPoint> = {};
      for (const row of data.value?.cockpit_history ?? []) m[row.trade_date] = row;
      return m;
    });
    const activeNodeCockpit = computed(() => {
      if (selectedDate.value && ckMap.value[selectedDate.value]) {
        return ckMap.value[selectedDate.value];
      }
      return data.value?.node ?? null;
    });
    const condLights = computed(() => {
      const nd = activeNodeCockpit.value;
      if (!nd) return [] as { label: string; ok: boolean }[];
      return COND_LABELS.map(([k, label]) => ({ label, ok: Boolean((nd as unknown as Record<string, unknown>)[k]) }));
    });
    const riskLights = computed(() => {
      const nd = activeNodeCockpit.value;
      if (!nd) return [] as { label: string; ok: boolean }[];
      return FLAG_LABELS.map(([k, label]) => ({ label, ok: Boolean((nd as unknown as Record<string, unknown>)[k]) }));
    });

    const stockColumns: Column[] = [
      { key: "ts_code", label: "代码", width: "86px" },
      { key: "name", label: "名称", width: "84px" },
      { key: "role_note", label: "环节定位与受益逻辑", width: "220px", ellipsis: true },
      {
        key: "empirical_score", label: "实证分位", align: "right", width: "76px",
        format: (r) => (r.empirical_score !== null && r.empirical_score !== undefined
          ? `Q${r.empirical_quintile ?? ''} ${Number(r.empirical_score).toFixed(0)}`
          : "–"),
        tone: (r) => (Number(r.empirical_quintile) >= 4 ? "ok" : Number(r.empirical_quintile) <= 1 ? "warn-cell" : ""),
      },
      {
        key: "empirical_gate", label: "风险闸门", align: "center", width: "72px",
        format: (r) => (r.empirical_gate === "PASS" ? "放行" : r.empirical_gate === "VETO" ? "红牌" : r.empirical_gate === "CAUTION" ? "警示" : "–"),
        tone: (r) => (r.empirical_gate === "PASS" ? "ok" : r.empirical_gate === "VETO" ? "warn-cell" : ""),
      },
      {
        key: "rhythm_label", label: "入场节奏", align: "center", width: "118px",
        format: (r) => (r.rhythm_label ? String(r.rhythm_label) : "–"),
        tone: (r) => (r.rhythm_code === "GOLDEN_CAPITULATION" || r.rhythm_code === "CAPITULATION" || r.rhythm_code === "LEFT_TRIAL" || r.rhythm_code === "RIGHT_SWEET" ? "ok" : r.rhythm_code === "SHORT_OVERHEAT" ? "warn-cell" : ""),
      },
      {
        key: "empirical_rr_60d", label: "60日盈亏比", align: "right", width: "80px",
        format: (r) => (r.empirical_rr_60d ? `${Number(r.empirical_rr_60d).toFixed(2)}:1` : "–"),
      },
      { key: "close", label: "收盘价", align: "right", format: (r) => num(r.close as number) },
      {
        key: "ret5", label: "5日", align: "right",
        format: (r) => pct(r.ret5 as number), tone: (r) => ((r.ret5 as number) >= 0 ? "up" : "down"),
      },
      {
        key: "ret20", label: "20日", align: "right",
        format: (r) => pct(r.ret20 as number), tone: (r) => ((r.ret20 as number) >= 0 ? "up" : "down"),
      },
      {
        key: "ret60", label: "60日", align: "right",
        format: (r) => pct(r.ret60 as number), tone: (r) => ((r.ret60 as number) >= 0 ? "up" : "down"),
      },
      {
        key: "above_ma20", label: "站上MA20", align: "center",
        format: (r) => (r.above_ma20 ? "是" : "否"),
        tone: (r) => (r.above_ma20 ? "ok" : "muted-cell"),
      },
      { key: "pb", label: "PB", align: "right", format: (r) => num(r.pb as number) },
      { key: "pe_ttm", label: "PE(TTM)", align: "right", format: (r) => num(r.pe_ttm as number, 1) },
      { key: "circ_mv", label: "流通市值", align: "right", format: (r) => moneyFromWan(r.circ_mv as number) },
      { key: "amt20", label: "20日均额", align: "right", format: (r) => moneyFromQian(r.amt20 as number) },
      { key: "added_date", label: "纳入日", width: "88px" },
    ];

    function jumpNode(nid: string) {
      navigate("node", `${parsed.value.chainId}:${nid}`);
    }
    function openChain() {
      navigate("chain", parsed.value.chainId);
    }
    function openCompany(code: unknown) {
      if (code) navigate("company", String(code));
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
      selectedDate, onSelectDate, resetDate, activeEmpirical, activeEmpiricalDate, isHistorical, activeNodeCockpit,
      condLights, riskLights, stockColumns, goBack, jumpNode, openChain, openCompany,
      pct, pct0, retCls, zoneCls, fmtIdx, fmtPct,
    };
  },
  template: `
    <section class="page">
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <button type="button" class="btn ghost" @click="goBack('chains')">← 返回上一页</button>
        <button v-if="data" type="button" class="btn ghost" @click="openChain">查看完整「{{ data.node.chain_name }}」地图</button>
      </div>
      <div v-if="error" class="panel danger">加载失败：{{ error }}</div>
      <template v-if="data">
        <header class="page-head">
          <div>
            <h1>{{ data.node.node_name }}</h1>
            <p class="sub">
              {{ data.node.chain_name }} · {{ data.node.stage_label }} · 锚点 {{ data.anchor_date }}
            </p>
          </div>
          <div class="head-meta">
            <span :class="retCls(data.node.ret20)">20日 {{ pct(data.node.ret20) }}</span>
            <span>广度 {{ pct0(data.node.above_ma20_ratio) }}</span>
            <span>PB分位 {{ pct0(data.node.q_pb) }}</span>
            <span>拥挤 {{ pct0(data.node.q_amt_share) }}</span>
            <span class="zone-pill" :class="zoneCls(data.node.zone_label)">{{ data.node.zone_label }}</span>
          </div>
        </header>

        <EmpiricalCard v-if="activeEmpirical" :empirical="activeEmpirical" mode="chain"
                       :active-date="activeEmpiricalDate" :is-historical="isHistorical" @reset-date="resetDate" />

        <div class="panel">
          <h2>供需逻辑与上下游联动</h2>
          <p style="margin:0 0 8px;">{{ data.node.logic }}</p>
          <p v-if="data.node.transmission_note" class="say wait"><span>传导</span>{{ data.node.transmission_note }}</p>
          <div class="chain-nav-links">
            <div v-if="data.upstream_nodes.length" class="chain-nav-group">
              <span class="muted">上游来源：</span>
              <span v-for="u in data.upstream_nodes" :key="u.node_id" class="watch-item" @click="jumpNode(u.node_id)">
                {{ u.node_name }} <i :class="retCls(u.ret20)">{{ pct(u.ret20) }}</i>
              </span>
            </div>
            <div v-if="data.downstream_nodes.length" class="chain-nav-group">
              <span class="muted">下游传导：</span>
              <span v-for="d in data.downstream_nodes" :key="d.node_id" class="watch-item" @click="jumpNode(d.node_id)">
                {{ d.node_name }} <i :class="retCls(d.ret20)">{{ pct(d.ret20) }}</i>
              </span>
            </div>
          </div>
        </div>

        <div class="panel" v-if="activeNodeCockpit">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
            <h2 style="margin:0;">环节 5+4 机会与风险判定</h2>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="tag" :class="isHistorical ? 'tag-shadow' : 'tag-is'">
                {{ isHistorical ? '历史回看：' + activeEmpiricalDate : '当前最新：' + activeEmpiricalDate }}
              </span>
              <button v-if="isHistorical" type="button" class="btn ghost" style="padding:3px 9px;font-size:11.5px;"
                      @click="resetDate">回到最新日</button>
            </div>
          </div>
          <div class="cockpit-summary">
            <span class="zone-pill" :class="zoneCls(activeNodeCockpit.zone_label)">{{ activeNodeCockpit.zone_label }}</span>
            <span class="muted">{{ activeNodeCockpit.zone_subtitle }}</span>
            <span class="mono-note">机会度 {{ activeNodeCockpit.opportunity_readiness.toFixed(0) }}% · 风险度 {{ activeNodeCockpit.risk_level.toFixed(0) }}%</span>
          </div>
          <div class="light-group-label">5 项机会条件</div>
          <div class="light-grid">
            <div v-for="l in condLights" :key="l.label" class="light" :class="l.ok ? 'on' : 'off'">
              <span class="dot"></span>{{ l.label }}<em>{{ l.ok ? '达标' : '未达' }}</em>
            </div>
          </div>
          <div class="light-group-label">4 项风险红牌</div>
          <div class="light-grid">
            <div v-for="l in riskLights" :key="l.label" class="light" :class="l.ok ? 'risk-on' : 'off'">
              <span class="dot"></span>{{ l.label }}<em>{{ l.ok ? '触发' : '未触发' }}</em>
            </div>
          </div>
          <p class="say met"><span>已达标</span>{{ activeNodeCockpit.met_conditions }}</p>
          <p class="say miss"><span>差什么</span>{{ activeNodeCockpit.missing_conditions }}</p>
          <p class="say wait"><span>等什么</span>{{ activeNodeCockpit.wait_for_trigger }}</p>
        </div>

        <div class="panel">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <h2 style="margin:0;">细分环节等权净值与均线（后复权 · 100 起步）</h2>
            <div class="win-tabs">
              <button v-for="opt in dayOptions" :key="opt.d" type="button" class="btn"
                      :class="days === opt.d ? 'active' : 'ghost'" @click="days = opt.d">{{ opt.label }}</button>
            </div>
          </div>
          <LineChart :labels="trendLabels" :series="trendSeries" :height="260"
                     :value-format="fmtIdx" sync-group="node-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
          <p class="muted">点击图表任意位置可定位至当天并回看上方 7 年实证分位与赔率；支持滚轮缩放、拖拽平移及双图同步联动。</p>
        </div>

        <div class="panel">
          <h2>环节内部广度走势</h2>
          <LineChart :labels="trendLabels" :series="breadthSeries" :height="190"
                     :value-format="fmtPct" sync-group="node-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
        </div>

        <div class="panel">
          <h2>核心受益上市公司（共 {{ data.stocks.length }} 只 · 点击行进入公司深度研究页）</h2>
          <p class="hint-line">池内变更均标注纳入日期（仅跟踪前瞻表现）；点击任意公司查看主营构成、财务表现、反方证据与巨潮公告。</p>
          <DataTable :columns="stockColumns" :rows="data.stocks" row-key="ts_code" :clickable="true" @row-click="openCompany" />
        </div>

        <div class="panel" v-if="data.announcements && data.announcements.length">
          <h2>环节近期官方公告（巨潮资讯 · 近 60 日）</h2>
          <ul class="news-list">
            <li v-for="(a, idx) in data.announcements" :key="idx">
              <span class="news-date">{{ a.ann_date }}</span>
              <span class="pill" :class="a.is_risk ? 'danger-cell' : 'ok'">{{ a.category }}</span>
              <strong style="cursor:pointer;white-space:nowrap;" @click="openCompany(a.ts_code)">{{ a.name || a.ts_code }}</strong>
              <a v-if="a.pdf_url" :href="a.pdf_url" target="_blank" rel="noopener" class="ann-link">{{ a.title }}</a>
              <span v-else class="news-title">{{ a.title }}</span>
            </li>
          </ul>
        </div>
      </template>
      <div v-else-if="!error" class="muted">加载中…</div>
    </section>
  `,
});
