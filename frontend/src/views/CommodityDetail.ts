/** 单个商品期货详情页：期货主连 vs 映射周期股同屏双轴对照图 + 点击任意历史日回看信号 + 三层验真股票清单。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { CommodityDetailResp, CommoditySeriesPoint } from "../api";
import LineChart from "../components/LineChart";
import { goBack, navigate } from "../lib/router";

export default defineComponent({
  name: "CommodityDetailView",
  components: { LineChart },
  props: {
    commodityKey: { type: String, required: true }, // "LC.GFE" 或 "LC.GFE:002407.SZ"
  },
  setup(props) {
    const parsed = computed(() => {
      const parts = props.commodityKey.split(":");
      return { futCode: parts[0] || "", initStock: parts[1] || "" };
    });

    const data = ref<CommodityDetailResp | null>(null);
    const error = ref("");
    const loading = ref(false);
    const days = ref(360);
    const activeStockCode = ref("");
    const selectedDate = ref("");
    const dayOptions = [
      { d: 120, label: "近半年" },
      { d: 250, label: "近 1 年" },
      { d: 360, label: "近 1.5 年" },
      { d: 500, label: "近 2 年" },
      { d: 900, label: "近 3.5 年" },
    ];
    let ac: AbortController | null = null;

    async function load() {
      if (!parsed.value.futCode) return;
      if (ac) ac.abort();
      ac = new AbortController();
      loading.value = true;
      error.value = "";
      try {
        const sc = activeStockCode.value || parsed.value.initStock || undefined;
        data.value = await api.commodityDetail(parsed.value.futCode, days.value, sc, ac.signal);
        if (!activeStockCode.value && data.value?.active_stock) {
          activeStockCode.value = data.value.active_stock.ts_code;
        }
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      } finally {
        loading.value = false;
      }
    }

    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch(() => props.commodityKey, () => {
      activeStockCode.value = parsed.value.initStock;
      selectedDate.value = "";
      void load();
    });
    watch(days, load);

    function switchStock(tsCode: string) {
      if (activeStockCode.value === tsCode) return;
      activeStockCode.value = tsCode;
      void load();
    }

    const chartLabels = computed(() => (data.value?.series ?? []).map((p) => p.trade_date));
    const chartSeries = computed(() => {
      const d = data.value;
      if (!d) return [];
      const s = d.series || [];
      const out = [
        {
          name: `${d.commodity.fut_name}主连 (${d.commodity.unit || "点"})`,
          color: "#1f6feb",
          yAxisIndex: 0 as const,
          points: s.map((p) => p.px ?? null),
        },
        {
          name: "期货 MA20",
          color: "#d97706",
          yAxisIndex: 0 as const,
          dashed: true,
          points: s.map((p) => p.ma20 ?? null),
        },
      ];
      if (d.active_stock) {
        out.push({
          name: `${d.active_stock.stock_name} (前复权价·右轴)`,
          color: "#059669",
          yAxisIndex: 1 as const,
          points: s.map((p) => p.stock_close_fwd ?? null),
        });
      }
      return out;
    });

    const activePoint = computed<CommoditySeriesPoint | null>(() => {
      const s = data.value?.series ?? [];
      if (!s.length) return null;
      if (selectedDate.value) {
        const hit = s.find((p) => p.trade_date === selectedDate.value);
        if (hit) return hit;
      }
      return s[s.length - 1];
    });

    const isHistorical = computed(() =>
      Boolean(selectedDate.value && data.value && selectedDate.value !== data.value.anchor_date),
    );

    const histSignalEvents = computed(() => {
      const s = data.value?.series ?? [];
      // 聚合同类连续触发区间的起止日期，方便用户一键点击跳到关键拐点！
      const events: { code: string; label: string; tone: string; date: string; px: number | null; stockClose: number | null; proof: string }[] = [];
      let lastKey = "";
      for (const p of s) {
        for (const sig of p.pair_signals || []) {
          const k = `${sig.code}`;
          if (k !== lastKey) {
            events.push({
              code: sig.code,
              label: sig.label,
              tone: sig.tone,
              date: p.trade_date,
              px: p.px,
              stockClose: p.stock_close_fwd,
              proof: sig.proof,
            });
            lastKey = k;
          }
        }
        if (!(p.pair_signals || []).length) {
          lastKey = "";
        }
      }
      return events.slice(-10).reverse();
    });

    function onSelectDate(d: string) {
      selectedDate.value = d;
    }
    function resetDate() {
      selectedDate.value = "";
    }
    function openCompany(tsCode: string) {
      navigate("company", tsCode);
    }

    const fmtLeft = (v: number) => (v >= 1000 ? v.toFixed(0) : v.toFixed(2));
    const fmtRight = (v: number) => v.toFixed(2);
    function fmtPct(v: number | null | undefined, digits = 1): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      const p = v * 100;
      return `${p >= 0 ? "+" : ""}${p.toFixed(digits)}%`;
    }
    function fmtPct0(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return `${(v * 100).toFixed(0)}%`;
    }
    function fmtPx(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return v >= 1000 ? v.toFixed(0) : v.toFixed(2);
    }
    function retCls(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "muted";
      return v >= 0 ? "up" : "down";
    }
    function sigBadgeCls(tone: string | null | undefined): string {
      if (tone === "good") return "comm-badge-good";
      if (tone === "bad") return "comm-badge-bad";
      if (tone === "warn") return "comm-badge-warn";
      if (tone === "info") return "comm-badge-info";
      return "comm-badge-muted";
    }

    return {
      data, error, loading, days, dayOptions, activeStockCode,
      selectedDate, isHistorical, activePoint, histSignalEvents,
      chartLabels, chartSeries, fmtLeft, fmtRight,
      switchStock, onSelectDate, resetDate, openCompany, goBack,
      fmtPct, fmtPct0, fmtPx, retCls, sigBadgeCls,
    };
  },
  template: `
    <section class="page">
      <div>
        <button type="button" class="btn ghost" @click="goBack('commodities')">← 返回商品周期雷达</button>
      </div>
      <div v-if="error" class="panel danger">加载失败：{{ error }}</div>
      <div v-else-if="loading && !data" class="panel muted">正在加载商品期货主连与映射周期股走势…</div>

      <template v-if="data">
        <header class="page-head">
          <div>
            <h1>
              {{ data.commodity.fut_name }}
              <span class="muted" style="font-size:15px;">{{ data.commodity.fut_code }}</span>
              <span class="comm-sig-badge" :class="sigBadgeCls(data.commodity.fut_signal_tone)" style="margin-left:8px;vertical-align:middle;">
                {{ data.commodity.fut_signal_label }}
              </span>
              <span v-if="data.commodity.phys_label" class="comm-sig-badge" :class="sigBadgeCls(data.commodity.phys_tone)" style="margin-left:6px;vertical-align:middle;" :title="(data.commodity.phys_summary || '') + ' ｜ 全行业厂库/社库: ' + (data.commodity.industry_inventory_label || '未接入(未知)')">
                可交割/近端：{{ data.commodity.phys_label }}
              </span>
            </h1>
            <p class="sub">
              {{ data.commodity.fut_group }} · 传导逻辑：{{ data.commodity.impact_note }} · 锚点 {{ data.anchor_date }}
            </p>
          </div>
          <div class="head-meta">
            <span>主连 {{ fmtPx(data.commodity.px) }} {{ data.commodity.unit }}</span>
            <span>2年分位 {{ fmtPct0(data.commodity.pct_2y) }}</span>
            <span>{{ data.commodity.ma_state }}</span>
          </div>
        </header>

        <div class="kpi-row">
          <div class="kpi">
            <span class="kpi-label">期货最新价 / MA20</span>
            <strong>{{ fmtPx(data.commodity.px) }} <small class="muted">/ {{ fmtPx(data.commodity.ma20) }}</small></strong>
          </div>
          <div class="kpi">
            <span class="kpi-label">2年 / 1年价位分位</span>
            <strong>{{ fmtPct0(data.commodity.pct_2y) }} <small class="muted">/ {{ fmtPct0(data.commodity.pct_1y) }}</small></strong>
          </div>
          <div class="kpi">
            <span class="kpi-label">5日 / 10日涨跌</span>
            <strong :class="retCls(data.commodity.ret10)">{{ fmtPct(data.commodity.ret5) }} / {{ fmtPct(data.commodity.ret10) }}</strong>
          </div>
          <div class="kpi">
            <span class="kpi-label">20日 / 60日涨跌</span>
            <strong :class="retCls(data.commodity.ret60)">{{ fmtPct(data.commodity.ret20) }} / {{ fmtPct(data.commodity.ret60) }}</strong>
          </div>
          <div class="kpi">
            <span class="kpi-label">均线周期结构</span>
            <strong>{{ data.commodity.ma_state }}</strong>
          </div>
          <div class="kpi" :title="data.inventory_methodology?.wsr_pct_1y_spec || ''">
            <span class="kpi-label">交易所可交割仓单(1年分位)</span>
            <strong>
              {{ data.commodity.wsr_pct_1y !== null && data.commodity.wsr_pct_1y !== undefined ? fmtPct0(data.commodity.wsr_pct_1y) : '无仓单' }}
              <small class="muted"> · {{ data.commodity.deliverable_inventory_label || '–' }}</small>
            </strong>
          </div>
          <div class="kpi" :title="data.inventory_methodology?.basis_pct_spec || ''">
            <span class="kpi-label">近远月定价(近月/主力-1)</span>
            <strong :class="retCls(data.commodity.basis_pct)">
              {{ fmtPct(data.commodity.basis_pct, 2) }}
              <small class="muted"> · {{ data.commodity.near_term_pricing_label || '–' }}</small>
            </strong>
          </div>
          <div class="kpi" :title="data.inventory_methodology?.industry_inventory_spec || ''">
            <span class="kpi-label">联合定级 / 全行业总库存</span>
            <strong :style="{ color: data.commodity.phys_code === 'TIGHT' ? '#059669' : (data.commodity.phys_code === 'OVERSUPPLY' ? '#d97706' : 'inherit') }">
              {{ data.commodity.phys_label || '中性/分歧' }}
              <small class="muted"> / 行业库:{{ data.commodity.industry_inventory_state || 'UNKNOWN' }}</small>
            </strong>
          </div>
          <div class="kpi">
            <span class="kpi-label">三层验真映射股</span>
            <strong>{{ data.stocks.length }} 只龙头</strong>
          </div>
        </div>

        <!-- 股期同屏双轴对照主图 -->
        <div class="panel">
          <div class="comm-chart-toolbar">
            <div>
              <h2 style="margin:0;">股期同屏双轴对照图（点击图中任意日期，回看当天股期分位与逃顶/共振信号）</h2>
              <p class="muted" style="font-size:12px;margin:4px 0 0;">
                左轴（蓝线/橙虚线）：{{ data.commodity.fut_name }}期货主连与 MA20 ｜ 右轴（绿线）：所选周期股动态前复权价
              </p>
            </div>
            <div class="comm-day-btns">
              <button v-for="o in dayOptions" :key="o.d" type="button" class="pill-btn"
                      :class="{ active: days === o.d }" @click="days = o.d">{{ o.label }}</button>
            </div>
          </div>

          <!-- 切换对照股票胶囊条 -->
          <div class="comm-stock-switcher">
            <span class="comm-filter-label">对照股票</span>
            <button v-for="s in data.stocks" :key="s.ts_code" type="button"
                    class="pill-btn"
                    :class="{ active: s.ts_code === activeStockCode }"
                    @click="switchStock(s.ts_code)">
              {{ s.stock_name }}
              <small v-if="s.corr_20d !== null && s.corr_20d !== undefined" style="opacity:0.8;margin-left:3px;">
                r={{ s.corr_20d.toFixed(2) }}
              </small>
            </button>
          </div>

          <!-- 点击任意历史日回看信息条 -->
          <div v-if="activePoint" class="comm-inspect-bar" :class="{ historical: isHistorical }">
            <div class="comm-inspect-left">
              <strong>{{ isHistorical ? '⏱ 历史回看' : '当前最新' }} {{ activePoint.trade_date }}</strong>
              <span>期货 <b>{{ fmtPx(activePoint.px) }}</b>（2y分位 <b>{{ fmtPct0(activePoint.pct_2y) }}</b> · {{ activePoint.ma_state }} · 20d <b :class="retCls(activePoint.ret20)">{{ fmtPct(activePoint.ret20) }}</b>）</span>
              <span v-if="activePoint.phys_summary" :title="'全行业厂库/社库: ' + (activePoint.industry_inventory_label || '未接入(未知)')">
                ｜ 可交割/近端 <b :style="{ color: activePoint.phys_code === 'TIGHT' ? '#059669' : (activePoint.phys_code === 'OVERSUPPLY' ? '#d97706' : 'inherit') }">{{ activePoint.phys_label }}</b>（{{ activePoint.phys_summary }} · 行业库{{ activePoint.industry_inventory_state || 'UNKNOWN' }}）
              </span>
              <span v-if="data.active_stock && activePoint.stock_close_fwd !== null">
                ｜ {{ data.active_stock.stock_name }} <b>{{ activePoint.stock_close_fwd.toFixed(2) }}</b>（估{{ activePoint.stock_valuation !== null && activePoint.stock_valuation !== undefined ? activePoint.stock_valuation.toFixed(0) : '–' }} · {{ activePoint.stock_rhythm_label || '–' }}）
              </span>
            </div>
            <div class="comm-inspect-right">
              <span v-for="sig in activePoint.pair_signals" :key="sig.code"
                    class="comm-sig-badge" :class="sigBadgeCls(sig.tone)" :title="sig.proof">
                {{ sig.label }}
              </span>
              <span v-if="!activePoint.pair_signals.length" class="comm-sig-badge" :class="sigBadgeCls(activePoint.fut_signal_tone)">
                {{ activePoint.fut_signal_label }}
              </span>
              <button v-if="isHistorical" type="button" class="btn ghost" style="padding:2px 8px;font-size:11.5px;" @click="resetDate">回到最新</button>
            </div>
          </div>

          <LineChart
            :labels="chartLabels"
            :series="chartSeries"
            :height="340"
            :dual-axis="true"
            :left-axis-name="data.commodity.fut_name"
            :right-axis-name="data.active_stock ? data.active_stock.stock_name : ''"
            :value-format="fmtLeft"
            :right-value-format="fmtRight"
            :selected-date="selectedDate"
            @select-date="onSelectDate"
          />

          <!-- 近期历史信号拐点速览（点击自动定位到该日） -->
          <div v-if="histSignalEvents.length" class="comm-events-strip">
            <span class="comm-filter-label">历史关键触发点（点击定位）</span>
            <button v-for="ev in histSignalEvents" :key="ev.date + ev.code" type="button"
                    class="comm-event-pill" :class="sigBadgeCls(ev.tone)"
                    :title="ev.proof"
                    @click="onSelectDate(ev.date)">
              {{ ev.date }} · {{ ev.label }}
            </button>
          </div>
        </div>

        <!-- 三层验真映射股票全表 -->
        <div class="panel">
          <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
            <h2 style="margin:0;">三层验真映射周期股（{{ data.stocks.length }} 只）</h2>
            <span class="muted" style="font-size:12px;">
              映射依据：最新年报分产品主营占比 + 申万三级行业硬约束 + 5年 20日涨跌相关系数 r（点击行进入个股深度页）
            </span>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>股票</th>
                  <th>申万三级</th>
                  <th>年报核心产品 / 占比</th>
                  <th class="num">股期相关 r</th>
                  <th class="num">现价</th>
                  <th class="num">20日 / 60日</th>
                  <th class="num">估值分位</th>
                  <th>个股节奏</th>
                  <th>今日股期信号</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="s in data.stocks" :key="s.ts_code" class="clickable" @click="openCompany(s.ts_code)">
                  <td>
                    <strong>{{ s.stock_name }}</strong>
                    <div class="muted" style="font-size:11px;">{{ s.ts_code }}</div>
                  </td>
                  <td>{{ s.sw_l3 || '–' }}</td>
                  <td>
                    <span>{{ s.mainbz_product || '产业链联动' }}</span>
                    <strong v-if="s.mainbz_rev_pct !== null && s.mainbz_rev_pct !== undefined && s.mainbz_rev_pct > 0"
                            style="margin-left:5px;color:#1f6feb;">
                      {{ s.mainbz_rev_pct.toFixed(1) }}%
                    </strong>
                  </td>
                  <td class="num">
                    <strong :style="{ color: (s.corr_20d || 0) >= 0.4 ? '#059669' : '#57606a' }">
                      {{ s.corr_20d !== null && s.corr_20d !== undefined ? s.corr_20d.toFixed(2) : '–' }}
                    </strong>
                  </td>
                  <td class="num">{{ s.close !== null && s.close !== undefined ? s.close.toFixed(2) : '–' }}</td>
                  <td class="num">
                    <span :class="retCls(s.s_ret20)">{{ fmtPct(s.s_ret20) }}</span>
                    <span class="muted"> / </span>
                    <span :class="retCls(s.s_ret60)">{{ fmtPct(s.s_ret60) }}</span>
                  </td>
                  <td class="num">{{ s.valuation_odds !== null && s.valuation_odds !== undefined ? s.valuation_odds.toFixed(0) : '–' }}</td>
                  <td>{{ s.rhythm_label || '–' }}</td>
                  <td>
                    <span v-for="sig in s.signals" :key="sig.code"
                          class="comm-sig-badge" :class="sigBadgeCls(sig.tone)"
                          :title="sig.proof + ' · ' + sig.horizon_text"
                          style="margin-right:4px;">
                      {{ sig.short_label }}
                    </span>
                    <span v-if="!s.signals.length" class="muted">–</span>
                  </td>
                  <td @click.stop>
                    <button type="button" class="btn ghost" style="padding:2px 8px;font-size:11.5px;"
                            @click="switchStock(s.ts_code)">
                      {{ s.ts_code === activeStockCode ? '✓ 图表对照中' : '叠加到图表' }}
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </section>
  `,
});
