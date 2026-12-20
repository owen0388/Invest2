/** 公司深度研究页：产业链位置、主营业务纯度、经营财务、估值走势、反方证据与巨潮官方公告。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { CompanyDetailResp } from "../api";
import DataTable from "../components/DataTable";
import type { Column } from "../components/DataTable";
import EmpiricalCard from "../components/EmpiricalCard";
import LineChart from "../components/LineChart";
import { goBack, navigate } from "../lib/router";
import { money, moneyFromQian, moneyFromWan, num, pct, roleNames } from "../lib/format";

const STAGE_LABEL: Record<string, string> = {
  upstream: "上游材料/设备",
  midstream: "中游制造/模组",
  downstream: "下游整机/应用",
};

export default defineComponent({
  name: "CompanyDetailView",
  components: { DataTable, EmpiricalCard, LineChart },
  props: { tsCode: { type: String, required: true } },
  setup(props) {
    const data = ref<CompanyDetailResp | null>(null);
    const error = ref("");
    const days = ref(250);
    const selectedDate = ref("");
    const histDelivery = ref<import("../api").FundamentalDelivery | null>(null);
    let delivAc: AbortController | null = null;
    const dayOptions = [
      { d: 60, label: "近 60 日" },
      { d: 120, label: "近 120 日" },
      { d: 250, label: "近 1 年" },
      { d: 500, label: "近 2 年" },
    ];
    let ac: AbortController | null = null;

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        data.value = await api.companyDetail(props.tsCode, days.value, ac.signal);
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => {
      ac?.abort();
      delivAc?.abort();
    });
    watch(() => props.tsCode, () => {
      selectedDate.value = "";
      histDelivery.value = null;
      void load();
    });
    watch(days, load);

    const trendLabels = computed(() => (data.value?.trend ?? []).map((p) => p.trade_date));
    const trendSeries = computed(() => {
      const t = data.value?.trend ?? [];
      return [
        { name: "动态前复权价", color: "#1f6feb", points: t.map((p) => p.close ?? null) },
        { name: "MA20", color: "#d97706", points: t.map((p) => p.ma20 ?? null) },
        { name: "MA60", color: "#059669", points: t.map((p) => p.ma60 ?? null) },
      ];
    });

    const finColumns: Column[] = [
      { key: "end_date", label: "报告期", width: "96px" },
      {
        key: "rev_yoy", label: "营收同比", align: "right",
        format: (r) => (r.rev_yoy === null || r.rev_yoy === undefined ? "–" : `${Number(r.rev_yoy).toFixed(1)}%`),
        tone: (r) => ((r.rev_yoy as number) >= 0 ? "up" : "down"),
      },
      {
        key: "np_yoy", label: "扣非净利同比", align: "right",
        format: (r) => (r.np_yoy === null || r.np_yoy === undefined ? "–" : `${Number(r.np_yoy).toFixed(1)}%`),
        tone: (r) => ((r.np_yoy as number) >= 0 ? "up" : "down"),
      },
      {
        key: "q_dedt", label: "单季扣非", align: "right",
        format: (r) => (r.q_dedt === null || r.q_dedt === undefined ? "–" : `${(Number(r.q_dedt) / 1e8).toFixed(2)}亿`),
        tone: (r) => ((r.q_dedt as number) >= 0 ? "up" : "down"),
      },
      {
        key: "q_dedt_qoq", label: "真单季环比", align: "right",
        format: (r) => (r.q_dedt_qoq === null || r.q_dedt_qoq === undefined ? "–" : `${Number(r.q_dedt_qoq) >= 0 ? "+" : ""}${Number(r.q_dedt_qoq).toFixed(1)}%`),
        tone: (r) => ((r.q_dedt_qoq as number) >= 0 ? "up" : "down"),
      },
      {
        key: "gm", label: "毛利率", align: "right",
        format: (r) => (r.gm === null || r.gm === undefined ? "–" : `${Number(r.gm).toFixed(1)}%`),
      },
      {
        key: "roe", label: "年化 ROE", align: "right",
        format: (r) => (r.roe === null || r.roe === undefined ? "–" : `${Number(r.roe).toFixed(1)}%`),
      },
      {
        key: "debt_ratio", label: "资产负债率", align: "right",
        format: (r) => (r.debt_ratio === null || r.debt_ratio === undefined ? "–" : `${Number(r.debt_ratio).toFixed(1)}%`),
        tone: (r) => ((r.debt_ratio as number) > 65 ? "warn-cell" : ""),
      },
      {
        key: "ocf", label: "经营现金流", align: "right",
        format: (r) => money(r.ocf as number),
        tone: (r) => ((r.ocf as number) < 0 ? "warn-cell" : ""),
      },
    ];

    function openNode(chainId: string, nodeId: string) {
      navigate("node", `${chainId}:${nodeId}`);
    }
    function openChain(chainId: string) {
      navigate("chain", chainId);
    }
    function openCommodity(futCode: string) {
      navigate("commodity", `${futCode}:${props.tsCode}`);
    }
    function sigBadgeCls(tone: string | null | undefined): string {
      if (tone === "good") return "comm-badge-good";
      if (tone === "bad") return "comm-badge-bad";
      if (tone === "warn") return "comm-badge-warn";
      if (tone === "info") return "comm-badge-info";
      return "comm-badge-muted";
    }
    function retCls(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "";
      return v >= 0 ? "up" : "down";
    }
    function pct0(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return `${(v * 100).toFixed(0)}%`;
    }
    const fmtPx = (v: number) => (Number.isFinite(v) ? v.toFixed(2) : "–");
    async function loadHistDelivery(d: string) {
      if (delivAc) delivAc.abort();
      if (!d || (data.value && d === data.value.anchor_date)) {
        histDelivery.value = null;
        return;
      }
      delivAc = new AbortController();
      try {
        const res = await api.companyDelivery(props.tsCode, d, delivAc.signal);
        histDelivery.value = res.fundamental_delivery ?? null;
      } catch (e) {
        if (!isAbortError(e)) histDelivery.value = null;
      }
    }
    const activeDelivery = computed(() => histDelivery.value ?? data.value?.fundamental_delivery ?? null);
    function onSelectDate(d: string) {
      selectedDate.value = d;
      void loadHistDelivery(d);
    }
    function resetDate() {
      selectedDate.value = "";
      histDelivery.value = null;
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
    const activeTrendPoint = computed(() => {
      const t = data.value?.trend ?? [];
      if (!t.length) return null;
      if (selectedDate.value) {
        const hit = t.find((p) => p.trade_date === selectedDate.value);
        if (hit) return hit;
      }
      return t[t.length - 1];
    });

    return {
      data, error, days, dayOptions, trendLabels, trendSeries, finColumns,
      selectedDate, onSelectDate, resetDate, activeEmpirical, activeEmpiricalDate, isHistorical, activeTrendPoint,
      activeDelivery,
      goBack, openNode, openChain, openCommodity, sigBadgeCls, retCls, pct0, fmtPx,
      money, moneyFromQian, moneyFromWan, num, pct, roleNames, STAGE_LABEL,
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
            <h1>{{ data.profile.name }} <span class="muted" style="font-size:15px;">{{ data.profile.ts_code }}</span></h1>
            <p class="sub">
              {{ data.profile.industry || 'A股上市公司' }} ·
              角色：{{ roleNames(data.profile.role_tags) }} ·
              锚点 {{ data.anchor_date }}
            </p>
          </div>
          <div class="head-meta">
            <span>现价 {{ num(data.profile.close) }}</span>
            <span :class="retCls(data.profile.ret20)">20日 {{ pct(data.profile.ret20) }}</span>
            <span>流通市值 {{ moneyFromWan(data.profile.circ_mv) }}</span>
            <span>20日均额 {{ moneyFromQian(data.profile.amt20) }}</span>
          </div>
        </header>

        <div class="kpi-row">
          <div class="kpi"><span class="kpi-label">PB / 3年分位</span>
            <strong>{{ num(data.profile.pb) }} <small class="muted">({{ pct0(data.profile.pb_pct_3y) }})</small></strong>
          </div>
          <div class="kpi"><span class="kpi-label">PE(TTM) / 3年分位</span>
            <strong>{{ num(data.profile.pe_ttm, 1) }} <small class="muted">({{ pct0(data.profile.pe_pct_3y) }})</small></strong>
          </div>
          <div class="kpi"><span class="kpi-label">股息率(TTM)</span>
            <strong>{{ data.profile.dv_ttm === null ? '–' : num(data.profile.dv_ttm, 2) + '%' }}</strong>
          </div>
          <div class="kpi"><span class="kpi-label">5日 / 60日涨跌</span>
            <strong :class="retCls(data.profile.ret60)">{{ pct(data.profile.ret5) }} / {{ pct(data.profile.ret60) }}</strong>
          </div>
          <div class="kpi"><span class="kpi-label">60日回撤</span>
            <strong>{{ pct(data.profile.drawdown60) }}</strong>
          </div>
          <div class="kpi" :class="data.profile.counter_evidence.length ? 'warn' : ''">
            <span class="kpi-label">反方证据 / 60日公告</span>
            <strong>{{ data.profile.counter_evidence.length }} 项 / {{ data.announcements.length }} 条</strong>
          </div>
        </div>

        <EmpiricalCard v-if="activeEmpirical" :empirical="activeEmpirical" mode="stock"
                       :active-date="activeEmpiricalDate" :is-historical="isHistorical" @reset-date="resetDate" />

        <div v-if="data.commodities && data.commodities.length" class="panel comm-company-box">
          <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
            <h2 style="margin:0;">关联商品期货先导风向标（点击展开股期双轴对照图）</h2>
            <span class="muted" style="font-size:12px;">领先财报 1~2 季度观测产品价格周期与高位逃顶信号</span>
          </div>
          <div class="comm-company-grid">
            <article v-for="cm in data.commodities" :key="cm.fut_code"
                     class="comm-company-item"
                     :class="{
                       'comm-card-bad': cm.fut_signal_tone === 'bad' || cm.signals.some(x => x.code === 'HIGH_TOP_ESCAPE'),
                       'comm-card-good': cm.fut_signal_tone === 'good' || cm.signals.some(x => x.kind === 'buy'),
                     }"
                     @click="openCommodity(cm.fut_code)">
              <div class="comm-company-top">
                <div>
                  <strong>{{ cm.fut_name }}</strong>
                  <span class="muted" style="font-size:11.5px;margin-left:5px;">{{ cm.fut_code }}</span>
                  <span v-if="cm.mainbz_rev_pct !== null && cm.mainbz_rev_pct !== undefined && cm.mainbz_rev_pct > 0"
                        class="comm-mini-tag" style="margin-left:6px;">
                    {{ cm.mainbz_product || '主营' }} {{ cm.mainbz_rev_pct.toFixed(0) }}%
                  </span>
                  <span v-if="cm.corr_20d !== null && cm.corr_20d !== undefined" class="comm-mini-tag muted" style="margin-left:4px;">
                    相关 r={{ cm.corr_20d.toFixed(2) }}
                  </span>
                </div>
                <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
                  <span v-if="cm.phys_label" class="comm-sig-badge" :class="sigBadgeCls(cm.phys_tone)"
                        :title="(cm.phys_summary || '') + ' ｜ 全行业厂库/社库: ' + (cm.industry_inventory_label || '未接入(未知)')">
                    {{ cm.phys_label }}
                  </span>
                  <span class="comm-sig-badge" :class="sigBadgeCls(cm.fut_signal_tone)">{{ cm.fut_signal_label }}</span>
                </div>
              </div>
              <div class="comm-company-metrics">
                <span>主连 <b>{{ cm.px !== null ? (cm.px >= 1000 ? cm.px.toFixed(0) : cm.px.toFixed(2)) : '–' }}</b> {{ cm.unit }}</span>
                <span>2年分位 <b>{{ pct0(cm.pct_2y) }}</b></span>
                <span :class="retCls(cm.ret20)">20日 {{ pct(cm.ret20) }}</span>
                <span :class="retCls(cm.ret60)">60日 {{ pct(cm.ret60) }}</span>
                <span class="muted">{{ cm.ma_state }}</span>
                <span v-if="cm.phys_summary" class="muted" style="font-size:11.5px;">｜ {{ cm.phys_summary }}</span>
              </div>
              <div v-if="cm.signals.length" class="comm-company-sigs">
                <span v-for="sig in cm.signals" :key="sig.code"
                      class="comm-sig-badge" :class="sigBadgeCls(sig.tone)">
                  {{ sig.label }} · {{ sig.proof }}
                </span>
              </div>
            </article>
          </div>
        </div>

        <div v-if="activeDelivery" class="panel" style="border-left:3px solid #1f6feb;">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <h2 style="margin:0;">公司财务兑现度 <small class="muted" style="font-weight:400;">FUNDAMENTAL_DELIVERY {{ activeDelivery.version }}</small></h2>
              <span class="comm-sig-badge" :class="sigBadgeCls(activeDelivery.delivery_tone)">{{ activeDelivery.delivery_label }}</span>
              <span class="comm-mini-tag muted">{{ activeDelivery.archetype_label }}</span>
            </div>
            <div class="muted" style="font-size:12px;">
              报告期 <strong>{{ activeDelivery.report_end_date }}</strong> · 公告日 <strong>{{ activeDelivery.ann_date }}</strong>
              · 历史同业：{{ activeDelivery.peer_industry_l2 || '未分类' }}（{{ activeDelivery.peer_sample_n }} 家已披露）
              <span v-if="isHistorical" style="color:#d97706;margin-left:4px;">· ⏱ 历史PIT({{ activeDelivery.as_of_date }})</span>
            </div>
          </div>
          <p class="hint-line" style="margin:0 0 10px;">
            {{ activeDelivery.archetype_focus }}（仅展示透明分项与同业分位，不硬凑虚假综合总分）
          </p>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;">
            <div v-for="dim in activeDelivery.dimensions" :key="dim.key"
                 style="border:1px solid var(--border,#e5e7eb);border-radius:8px;padding:10px 12px;background:var(--bg-soft,#f8fafc);">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px;">
                <span class="muted" style="font-size:12px;">{{ dim.title }}</span>
                <span class="comm-mini-tag" :class="sigBadgeCls(dim.tone)">{{ dim.status }}</span>
              </div>
              <div style="font-size:15px;font-weight:600;margin-bottom:3px;">{{ dim.value_text }}</div>
              <div v-if="dim.delta_text" class="muted" style="font-size:11.5px;margin-bottom:4px;">{{ dim.delta_text }}</div>
              <div class="muted" style="font-size:11px;display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;border-top:1px dashed var(--border,#e5e7eb);padding-top:4px;">
                <span>同业中位 {{ dim.peer_median_text }}</span>
                <span v-if="dim.peer_pct !== null && dim.peer_pct !== undefined">同业 <b>{{ dim.peer_pct.toFixed(0) }}%</b> 分位</span>
                <span>有效 {{ dim.peer_valid_n }}/{{ dim.peer_total_n }}<template v-if="dim.peer_missing_pct !== null && dim.peer_missing_pct > 0"> (缺{{ dim.peer_missing_pct.toFixed(0) }}%)</template></span>
              </div>
            </div>
          </div>
          <p class="muted" style="font-size:11.5px;margin:8px 0 0;">{{ activeDelivery.pit_note }}</p>
        </div>

        <div class="panel">
          <h2>产业链位置与受益逻辑</h2>
          <div v-if="data.profile.chain_positions.length" class="card-grid">
            <article v-for="(p, idx) in data.profile.chain_positions" :key="idx"
                     class="cockpit-card zone-left" @click="openNode(p.chain_id, p.node_id)">
              <header class="card-head">
                <div class="card-title">
                  <strong>{{ p.node_name }}</strong>
                  <span class="badge-style">{{ STAGE_LABEL[p.stage] || p.stage }}</span>
                </div>
                <span class="badge-lv" @click.stop="openChain(p.chain_id)">{{ p.chain_name }}</span>
              </header>
              <p class="say met" style="margin:4px 0 0;"><span>定位</span>{{ p.role_note }}</p>
              <span class="muted">纳入跟踪：{{ p.added_date || '—' }}（点击进入环节详情）</span>
            </article>
          </div>
          <p v-else class="muted">该股暂未纳入 <code>config/industry_chains.yaml</code> 核心产业链池，可随时按需加入开启主营构成与巨潮公告跟踪。</p>
        </div>

        <div class="chain-hl-grid">
          <div class="panel">
            <h2>真实受益程度 · 主营业务构成 <small class="muted" v-if="data.profile.mainbz_date">（{{ data.profile.mainbz_date }}）</small></h2>
            <p class="hint-line">来自 Tushare 官方财报按产品拆分营收，用于核验真实业务纯度而非概念标签。</p>
            <div v-if="data.profile.mainbz.length" style="display:flex;flex-direction:column;gap:8px;">
              <div v-for="m in data.profile.mainbz" :key="m.item" class="mainbz-row">
                <div style="display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:3px;">
                  <strong>{{ m.item }}</strong>
                  <span class="mono-note">{{ m.share_pct.toFixed(1) }}% · {{ money(m.sales) }}</span>
                </div>
                <div class="bar"><div class="bar-fill opp" :style="{ width: Math.min(100, m.share_pct) + '%' }"></div></div>
              </div>
            </div>
            <p v-else class="muted">暂无最新分产品营收构成数据。</p>
          </div>

          <div class="panel">
            <h2>风险与反方证据清单（纯客观量化触发）</h2>
            <p class="hint-line">只展示真实数据触发的估值、动量反转、财务排雷与负面公告事实，不输出主观评级。</p>
            <div v-if="data.profile.counter_evidence.length" style="display:flex;flex-direction:column;gap:8px;">
              <div v-for="(ce, idx) in data.profile.counter_evidence" :key="idx"
                   class="callout" :class="ce.level === 'high' ? 'danger' : 'warn'">
                <strong>{{ ce.title }}</strong>：{{ ce.detail }}
              </div>
            </div>
            <div v-else class="callout">
              当前未触发估值高位、追涨反转、财务排雷或负面公告红牌；仍须结合行业竞争格局与订单兑现独立判断。
            </div>
          </div>
        </div>

        <div class="panel" v-if="data.trend.length">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <h2 style="margin:0;">技术走势与均线（动态前复权）</h2>
            <div class="win-tabs">
              <button v-for="opt in dayOptions" :key="opt.d" type="button" class="btn"
                      :class="days === opt.d ? 'active' : 'ghost'" @click="days = opt.d">{{ opt.label }}</button>
            </div>
          </div>
          <LineChart :labels="trendLabels" :series="trendSeries" :height="260" :value-format="fmtPx"
                     :selected-date="selectedDate" @select-date="onSelectDate" />
          <p class="muted" v-if="activeTrendPoint" style="margin-top:6px;">
            {{ isHistorical ? '已定位历史日' : '最新交易日' }} <strong>{{ activeTrendPoint.trade_date }}</strong>：
            收盘 {{ num(activeTrendPoint.close) }} · MA20 {{ num(activeTrendPoint.ma20) }} · MA60 {{ num(activeTrendPoint.ma60) }}
            （点击走势图任意位置可定位当天并回看上方 7 年实证分位与赔率；支持滚轮缩放与拖拽平移）
          </p>
        </div>

        <div class="panel">
          <h2>经营表现与财务质量（近 8 期 PIT 财报）</h2>
          <DataTable :columns="finColumns" :rows="data.profile.financials" row-key="end_date"
                     empty="暂无历史财报序列。" />
        </div>

        <div class="panel">
          <h2>官方公告证据时间轴（巨潮资讯 · 近 60 日）</h2>
          <p class="hint-line">已过滤纯程序性噪音，按事件类型客观分类；点击标题直达巨潮官方 PDF 原文。</p>
          <ul v-if="data.announcements.length" class="news-list">
            <li v-for="(a, idx) in data.announcements" :key="idx">
              <span class="news-date">{{ a.ann_date }}</span>
              <span class="pill" :class="a.is_risk ? 'danger-cell' : 'ok'">{{ a.category }}</span>
              <a v-if="a.pdf_url" :href="a.pdf_url" target="_blank" rel="noopener" class="ann-link">{{ a.title }}</a>
              <span v-else class="news-title">{{ a.title }}</span>
            </li>
          </ul>
          <p v-else class="muted">近 60 日无核心分类公告。</p>
        </div>
      </template>
      <div v-else-if="!error" class="muted">加载中…</div>
    </section>
  `,
});
