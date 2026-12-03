/** 模块 3：板块详情与证据链。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { BoardDetail, CockpitBoard, CockpitHistoryPoint } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import EmpiricalCard from "../components/EmpiricalCard";
import LineChart from "../components/LineChart";
import { CALIBER_LABEL, ROLE_LABEL, moneyFromQian, num, pct, riskList, roleList, roleNames, score } from "../lib/format";
import { goBack, navigate } from "../lib/router";

export default defineComponent({
  name: "BoardDetailView",
  components: { DataTable, EmpiricalCard, LineChart },
  props: { boardId: { type: String, required: true } },
  setup(props) {
    const data = ref<BoardDetail | null>(null);
    const error = ref("");
    const days = ref(250);
    const selectedDate = ref("");
    const dayOptions = [
      { d: 60, label: "近 60 日" },
      { d: 120, label: "近 120 日" },
      { d: 250, label: "近 1 年" },
      { d: 500, label: "近 2 年" },
      { d: 750, label: "近 3 年" },
      { d: 2500, label: "全部历史" },
    ];
    let ac: AbortController | null = null;

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        data.value = await api.board(props.boardId, days.value, ac.signal);
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch(() => props.boardId, () => {
      selectedDate.value = "";
      void load();
    });
    watch(days, load);
    function onSelectDate(d: string) {
      selectedDate.value = d;
    }
    function resetDate() {
      selectedDate.value = "";
    }
    function openCompany(code: unknown) {
      if (code) navigate("company", String(code));
    }
    const refRowKey = (r: Record<string, unknown>) =>
      `${r.segment ?? ""}_${r.vehicle ?? ""}_${r.role ?? ""}_${r.top_n ?? ""}`;
    const fmtIdx = (v: number) => (Number.isFinite(v) ? v.toFixed(2) : "–");
    const fmtPct = (v: number) => (Number.isFinite(v) ? `${(v * 100).toFixed(1)}%` : "–");
    const fmtScorePct = (v: number) => (Number.isFinite(v) ? `${v.toFixed(0)}%` : "–");

    const trendLabels = computed(() => (data.value?.trend ?? []).map((p) => p.trade_date));
    const trendSeries = computed(() => {
      const t = data.value?.trend ?? [];
      return [
        { name: "收盘", color: "#1f6feb", points: t.map((p) => p.close ?? null) },
        { name: "MA20", color: "#d97706", points: t.map((p) => p.ma20 ?? null) },
        { name: "MA60", color: "#059669", points: t.map((p) => p.ma60 ?? null) },
      ];
    });
    const breadthLabels = computed(() => (data.value?.breadth ?? []).map((p) => p.trade_date));
    const breadthSeries = computed(() => {
      const b = data.value?.breadth ?? [];
      return [
        { name: "上涨占比", color: "#1f6feb", points: b.map((p) => p.up_ratio ?? null) },
        { name: "站上 MA20 占比", color: "#7c3aed", points: b.map((p) => p.above_ma20_ratio ?? null) },
      ];
    });
    const ckHistory = computed(() => data.value?.cockpit_history ?? []);
    const ckLabels = computed(() => ckHistory.value.map((p) => p.trade_date));
    const ckSeries = computed(() => [
      { name: "机会度 (%)", color: "#d97706", points: ckHistory.value.map((p) => p.opportunity_readiness ?? null) },
      { name: "风险度 (%)", color: "#c0392b", points: ckHistory.value.map((p) => p.risk_level ?? null) },
    ]);
    const ckMap = computed(() => {
      const m: Record<string, CockpitHistoryPoint> = {};
      for (const row of ckHistory.value) m[row.trade_date] = row;
      return m;
    });
    const activeCockpit = computed<CockpitHistoryPoint | CockpitBoard | null>(() => {
      if (selectedDate.value && ckMap.value[selectedDate.value]) {
        return ckMap.value[selectedDate.value];
      }
      return data.value?.cockpit ?? (ckHistory.value.length ? ckHistory.value[ckHistory.value.length - 1] : null);
    });
    const activeCockpitDate = computed(() => {
      if (selectedDate.value && ckMap.value[selectedDate.value]) return selectedDate.value;
      return data.value?.anchor_date ?? "";
    });
    const isHistorical = computed(
      () => Boolean(selectedDate.value && data.value && selectedDate.value !== data.value.anchor_date),
    );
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

    const etfColumns: Column[] = [
      { key: "etf_code", label: "ETF", width: "96px" },
      { key: "etf_name", label: "名称" },
      { key: "overlap", label: "纯度", align: "right", format: (r) => pct(r.overlap as number) },
      { key: "amt20", label: "20日均额", align: "right", format: (r) => moneyFromQian(r.amt20 as number) },
      { key: "ret20", label: "20日", align: "right", format: (r) => pct(r.ret20 as number) },
      { key: "premium", label: "折溢价", align: "right", format: (r) => pct(r.premium as number, 2) },
      { key: "board_deviation", label: "对板指偏离", align: "right", format: (r) => pct(r.board_deviation as number) },
    ];

    const roleColumns: Column[] = [
      { key: "ts_code", label: "代码", width: "92px" },
      { key: "name", label: "名称", width: "96px" },
      {
        key: "role_tags", label: "角色",
        format: (r) => roleNames(r.role_tags as string),
        tone: (r) => (roleList(r.role_tags as string).includes("leader") ? "danger-cell" : ""),
      },
      { key: "risk_tags", label: "排雷", format: (r) => riskList(r.risk_tags as string).join("、") || "—" },
      { key: "ret20", label: "20日", align: "right", format: (r) => pct(r.ret20 as number) },
      { key: "dd20", label: "回撤", align: "right", format: (r) => pct(r.dd20 as number) },
      { key: "pb_pct", label: "PB分位", align: "right", format: (r) => score(r.pb_pct as number) },
      { key: "v_close_fwd", label: "展示价", align: "right", format: (r) => num(r.v_close_fwd as number) },
    ];

    const refColumns: Column[] = [
      { key: "segment", label: "分段" },
      { key: "vehicle", label: "载体" },
      { key: "role", label: "角色", format: (r) => ROLE_LABEL[String(r.role || "")] || String(r.role || "—") },
      { key: "top_n", label: "N", align: "right", format: (r) => String(r.top_n ?? "—") },
      { key: "excess_ann", label: "净超额", align: "right", format: (r) => pct(r.excess_ann as number, 2) },
      { key: "gross_excess_ann", label: "毛超额", align: "right", format: (r) => pct(r.gross_excess_ann as number, 2) },
      { key: "cost_drag_ann", label: "成本", align: "right", format: (r) => pct(r.cost_drag_ann as number, 2) },
      { key: "oos_label", label: "标签", format: (r) => String(r.oos_label || "IS") },
    ];

    const COND_LABELS: [keyof CockpitHistoryPoint, string][] = [
      ["cond_val_low", "赔率安全垫"],
      ["cond_crowd_low", "筹码冷清出清"],
      ["cond_trend_turn", "趋势弱转强"],
      ["cond_breadth_up", "内部广度扩散"],
      ["cond_flow_ok", "资金未背离"],
    ];
    const FLAG_LABELS: [keyof CockpitHistoryPoint, string][] = [
      ["flag_crowd_high", "极度拥挤"],
      ["flag_accel_high", "加速赶顶"],
      ["flag_breadth_div", "指数广度顶背离"],
      ["flag_leader_drop", "龙头反杀 / 资金派发"],
    ];

    const condLights = computed(() => {
      const ck = activeCockpit.value;
      if (!ck) return [] as { label: string; ok: boolean; kind: string }[];
      return COND_LABELS.map(([k, label]) => ({ label, ok: Boolean(ck[k]), kind: "opp" }));
    });
    const riskLights = computed(() => {
      const ck = activeCockpit.value;
      if (!ck) return [] as { label: string; ok: boolean; kind: string }[];
      return FLAG_LABELS.map(([k, label]) => ({ label, ok: Boolean(ck[k]), kind: "risk" }));
    });

    return {
      data, error, days, dayOptions, selectedDate, onSelectDate, resetDate, goBack, openCompany,
      load, trendLabels, trendSeries, breadthLabels, breadthSeries, ckHistory, ckLabels, ckSeries,
      activeCockpit, activeCockpitDate, isHistorical, activeEmpirical,
      etfColumns, roleColumns, refColumns, refRowKey, fmtIdx, fmtPct, fmtScorePct, CALIBER_LABEL, pct, score,
      condLights, riskLights,
    };
  },
  template: `
    <section class="page">
      <div>
        <button type="button" class="btn ghost" @click="goBack()">← 返回上一页</button>
      </div>
      <div v-if="error" class="panel danger">加载失败：{{ error }}</div>
      <template v-if="data">
        <header class="page-head">
          <div>
            <h1>{{ data.info.board_name }}</h1>
            <p class="sub">
              {{ CALIBER_LABEL[data.info.caliber] || data.info.caliber }} · {{ data.info.level }} ·
              锚点 {{ data.anchor_date }}
              <span class="tag" :class="data.oos_label ? 'tag-burn' : 'tag-is'">{{ data.oos_label || 'IS 段' }}</span>
            </p>
          </div>
          <div class="head-meta">
            <span>强度分位 {{ score(data.info.strength_pct) }}</span>
            <span>W-buffer #{{ data.info.pool_rank }}</span>
            <span>{{ data.info.zone_status }}</span>
          </div>
        </header>

        <EmpiricalCard v-if="activeEmpirical" :empirical="activeEmpirical" mode="board"
                       :active-date="activeCockpitDate" :is-historical="isHistorical" @reset-date="resetDate" />

        <div class="panel" v-if="activeCockpit">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
            <h2 style="margin:0;">驾驶舱 · 5 项机会条件 + 4 项风险红牌</h2>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="tag" :class="isHistorical ? 'tag-shadow' : 'tag-is'">
                {{ isHistorical ? '历史回看：' + activeCockpitDate : '当前最新：' + activeCockpitDate }}
              </span>
              <button v-if="isHistorical" type="button" class="btn ghost" style="padding:3px 9px;font-size:11.5px;"
                      @click="resetDate">回到最新日</button>
              <span v-else class="muted">（点击下方图表任意日期可回看当天状态）</span>
            </div>
          </div>
          <div class="cockpit-summary">
            <span class="zone-pill" :class="'zone-' + (activeCockpit.zone_label === '风险预警区' ? 'risk'
              : activeCockpit.zone_label === '右侧机会区' ? 'right'
              : activeCockpit.zone_label === '左侧击球区' ? 'left'
              : activeCockpit.zone_label === '临界观察区' ? 'edge'
              : activeCockpit.zone_label === '趋势持有区' ? 'trend' : 'normal')">
              {{ activeCockpit.zone_label }}
            </span>
            <span class="muted">{{ activeCockpit.zone_subtitle }}</span>
            <span class="mono-note">机会度 {{ activeCockpit.opportunity_readiness.toFixed(0) }}% ·
              风险度 {{ activeCockpit.risk_level.toFixed(0) }}%</span>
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
          <p class="say met"><span>已达标</span>{{ activeCockpit.met_conditions }}</p>
          <p class="say miss"><span>差什么</span>{{ activeCockpit.missing_conditions }}</p>
          <p class="say wait"><span>等什么</span>{{ activeCockpit.wait_for_trigger }}</p>
        </div>

        <div class="panel">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <h2 style="margin:0;">板块指数与均线</h2>
            <div class="win-tabs">
              <button v-for="opt in dayOptions" :key="opt.d" type="button" class="btn"
                      :class="days === opt.d ? 'active' : 'ghost'" @click="days = opt.d">{{ opt.label }}</button>
            </div>
          </div>
          <LineChart :labels="trendLabels" :series="trendSeries" :height="280"
                     :value-format="fmtIdx" sync-group="board-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
          <p class="muted">点击图表任意位置可切换上方驾驶舱至当天历史快照；支持滚轮缩放、拖拽平移及三图同步联动。</p>
        </div>

        <div class="panel" v-if="ckHistory.length">
          <h2>历史机会度与风险度（点击任意日期回看上方 5+4 灯牌）</h2>
          <LineChart :labels="ckLabels" :series="ckSeries" :height="210"
                     :value-format="fmtScorePct" sync-group="board-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
        </div>

        <div class="panel">
          <h2>广度走势</h2>
          <LineChart v-if="data.breadth.length" :labels="breadthLabels" :series="breadthSeries" :height="240"
                     :value-format="fmtPct" sync-group="board-detail"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
          <p v-else class="muted">该板块无广度序列。</p>
        </div>

        <div class="panel">
          <h2>映射 ETF</h2>
          <DataTable :columns="etfColumns" :rows="data.etfs" row-key="etf_code"
                     empty="该板块当前没有可执行 ETF —— 雷达页标为「不可执行」，对应仓位只能是现金。" />
        </div>

        <div class="panel">
          <h2>成分股角色结构（按 20 日涨幅分位排序）</h2>
          <p class="hint-line">「领涨龙头」为追涨反转风险提示；「财务排雷」已按 P1 落盘字段排雷，原因在「排雷」列。</p>
          <DataTable :columns="roleColumns" :rows="data.roles" row-key="ts_code" :clickable="true" @row-click="openCompany" />
        </div>

        <div class="panel">
          <h2>W-buffer 进出轨迹（近 52 期）</h2>
          <div class="track-row">
            <span v-for="t in data.pool_track" :key="t.rebalance_date"
                  class="track-cell" :class="t.in_pool ? 'in' : 'out'"
                  :title="t.rebalance_date + (t.oos_label ? ' · ' + t.oos_label : '')">
            </span>
          </div>
          <p class="muted">每格一期；实心 = 该期在池。虚线分隔处为 BURNED_OOS 起点（2024-07-01）之后。</p>
        </div>

        <div class="panel">
          <h2>新闻线索（东财标题级）</h2>
          <ul v-if="data.news.length" class="news-list">
            <li v-for="n in data.news" :key="n.trade_date">
              <span class="news-date">{{ n.trade_date }}</span>
              <span class="news-count">{{ n.news_count }} 条</span>
              <span class="news-title">{{ n.titles }}</span>
            </li>
          </ul>
          <p v-else class="muted">该板块暂无已采集的标题级新闻线索（P1 采集范围有限）。</p>
        </div>

        <div class="panel">
          <h2>参照：P7 三载体结论</h2>
          <p class="hint-line">{{ data.reference.note }}</p>
          <DataTable :columns="refColumns" :rows="data.reference.rows" :row-key="refRowKey" max-height="320px" />
          <p class="muted">{{ data.benchmark_disclaimer }}</p>
        </div>
      </template>
      <div v-else-if="!error" class="muted">加载中…</div>
    </section>
  `,
});
