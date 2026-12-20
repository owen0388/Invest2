/** 商品期货周期先导雷达（48 品种期货主连 × 财报主营/申万行业/股期相关性三层验真映射）。 */
import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { api, isAbortError } from "../api";
import type { CommoditiesResp, CommodityItem, CommodityRadarHit } from "../api";
import { navigate } from "../lib/router";
import { commoditiesState } from "../lib/viewState";

const RADAR_ORDER = [
  { code: "DOUBLE_ICE", icon: "💎", cls: "comm-radar-good" },
  { code: "EXTREME_BOTTOM_TURN", icon: "🌱", cls: "comm-radar-good" },
  { code: "LOW_WAVE1_BREAK", icon: "🚀", cls: "comm-radar-wave1" },
  { code: "HIGH_TOP_ESCAPE", icon: "🚨", cls: "comm-radar-bad" },
] as const;

const SIGNAL_FILTERS = [
  { key: "", label: "全部品种" },
  { key: "BUY_SIG", label: "★ 今日有买点共振" },
  { key: "TIGHT", label: "🔥 可交割偏紧" },
  { key: "OVERSUPPLY", label: "⚠ 交割压力·贴水警示" },
  { key: "WARN_SIG", label: "🚨 今日有逃顶警报" },
  { key: "LOW20", label: "2年极低位 (≤20%)" },
  { key: "HIGH80", label: "2年极高位 (≥80%)" },
] as const;

export default defineComponent({
  name: "CommoditiesView",
  setup() {
    const data = ref<CommoditiesResp | null>(null);
    const error = ref("");
    const loading = ref(false);
    const expandedRadar = ref<Record<string, boolean>>({});
    let ac: AbortController | null = null;

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      loading.value = true;
      error.value = "";
      try {
        data.value = await api.commodities(ac.signal);
        await nextTick();
        if (commoditiesState.scrollY > 0) {
          window.scrollTo({ top: commoditiesState.scrollY, behavior: "auto" });
        }
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      } finally {
        loading.value = false;
      }
    }

    onMounted(load);
    onBeforeUnmount(() => {
      commoditiesState.scrollY = window.scrollY || 0;
      ac?.abort();
    });

    const radarCards = computed(() => {
      const d = data.value;
      if (!d) return [];
      return RADAR_ORDER.map((r) => {
        const meta = d.signal_meta[r.code];
        const hits = d.radar[r.code] || [];
        return {
          ...r,
          meta,
          hits,
          visibleHits: expandedRadar.value[r.code] ? hits : hits.slice(0, 6),
        };
      });
    });

    const filteredGroups = computed(() => {
      const d = data.value;
      if (!d) return [];
      const grp = commoditiesState.group;
      const sf = commoditiesState.signalFilter;
      const kw = commoditiesState.keyword.trim().toLowerCase();

      return d.groups
        .filter((g) => !grp || g.group === grp)
        .map((g) => {
          const items = g.items.filter((c) => {
            if (sf === "BUY_SIG") {
              const codes = c.pair_signal_codes || [];
              const hit = codes.includes("DOUBLE_ICE")
                || codes.includes("EXTREME_BOTTOM_TURN")
                || codes.includes("LOW_WAVE1_BREAK")
                || c.fut_signal_code === "EXTREME_BOTTOM_TURN"
                || c.fut_signal_code === "LOW_WAVE1_BREAK";
              if (!hit) return false;
            } else if (sf === "TIGHT") {
              if (c.phys_code !== "TIGHT") return false;
            } else if (sf === "OVERSUPPLY") {
              if (c.phys_code !== "OVERSUPPLY") return false;
            } else if (sf === "WARN_SIG") {
              const codes = c.pair_signal_codes || [];
              if (!codes.includes("HIGH_TOP_ESCAPE") && c.fut_signal_code !== "HIGH_TOP_ESCAPE") return false;
            } else if (sf === "LOW20") {
              if (c.pct_2y === null || c.pct_2y === undefined || c.pct_2y > 0.2) return false;
            } else if (sf === "HIGH80") {
              if (c.pct_2y === null || c.pct_2y === undefined || c.pct_2y < 0.8) return false;
            }
            if (kw) {
              const inFut = c.fut_name.toLowerCase().includes(kw)
                || c.fut_code.toLowerCase().includes(kw)
                || c.fut_group.toLowerCase().includes(kw);
              const inStocks = (c.stocks || []).some(
                (s) => s.stock_name.toLowerCase().includes(kw) || s.ts_code.toLowerCase().includes(kw),
              );
              if (!inFut && !inStocks) return false;
            }
            return true;
          });
          return { ...g, items };
        })
        .filter((g) => g.items.length > 0);
    });

    function openCommodity(futCode: string, stockCode = "") {
      commoditiesState.scrollY = window.scrollY || 0;
      navigate("commodity", stockCode ? `${futCode}:${stockCode}` : futCode);
    }

    function openCompany(tsCode: string) {
      commoditiesState.scrollY = window.scrollY || 0;
      navigate("company", tsCode);
    }

    function toggleRadarExpand(code: string) {
      expandedRadar.value = { ...expandedRadar.value, [code]: !expandedRadar.value[code] };
    }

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
      if (v >= 1000) return v.toFixed(0);
      return v.toFixed(2);
    }

    function retCls(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "muted";
      return v >= 0 ? "up" : "down";
    }

    function pctBarColor(v: number | null | undefined): string {
      if (v === null || v === undefined) return "#94a3b8";
      if (v <= 0.15) return "#059669";
      if (v <= 0.35) return "#10b981";
      if (v >= 0.8) return "#dc2626";
      if (v >= 0.65) return "#f59e0b";
      return "#3b82f6";
    }

    function sigBadgeCls(tone: string): string {
      if (tone === "good") return "comm-badge-good";
      if (tone === "bad") return "comm-badge-bad";
      if (tone === "warn") return "comm-badge-warn";
      if (tone === "info") return "comm-badge-info";
      return "comm-badge-muted";
    }

    function hitSigBadge(h: CommodityRadarHit): string {
      if (h.mainbz_rev_pct !== null && h.mainbz_rev_pct !== undefined && h.mainbz_rev_pct > 0) {
        return `主营 ${h.mainbz_rev_pct.toFixed(0)}%`;
      }
      return h.mainbz_product || "";
    }

    function stockHasEscape(c: CommodityItem, tsCode: string): boolean {
      const st = (c.stocks || []).find((s) => s.ts_code === tsCode);
      return Boolean(st && st.signals.some((x) => x.code === "HIGH_TOP_ESCAPE"));
    }

    function stockHasBuy(c: CommodityItem, tsCode: string): boolean {
      const st = (c.stocks || []).find((s) => s.ts_code === tsCode);
      return Boolean(st && st.signals.some((x) => x.kind === "buy"));
    }

    return {
      data, error, loading, commoditiesState, SIGNAL_FILTERS,
      radarCards, filteredGroups, expandedRadar,
      openCommodity, openCompany, toggleRadarExpand,
      fmtPct, fmtPct0, fmtPx, retCls, pctBarColor, sigBadgeCls, hitSigBadge,
      stockHasEscape, stockHasBuy,
    };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>商品周期先导雷达</h1>
          <p class="sub">
            48 个主流商品期货主连 ×「财报主营纯度 · 申万三级行业 · 5年股期相关性」三层验真映射 ·
            领先季报 1~2 个季度捕捉底部起爆与高位逃顶
          </p>
        </div>
        <div class="head-meta" v-if="data">
          <span>锚点 {{ data.anchor_date }}</span>
          <span v-if="data.signal_version">口径 {{ data.signal_version }}</span>
          <span>{{ data.total_commodities }} 品种</span>
          <span>{{ data.unique_stocks }} 只周期龙头</span>
          <span>{{ data.total_links }} 条验真映射</span>
        </div>
      </header>

      <div v-if="error" class="panel danger">加载失败：{{ error }}</div>
      <div v-else-if="loading && !data" class="panel muted">正在加载 48 品种商品期货与周期股联动数据…</div>

      <template v-if="data">
        <!-- 顶部 4 张实证信号雷达卡 -->
        <div class="comm-radar-grid">
          <article v-for="card in radarCards" :key="card.code" class="panel comm-radar-card" :class="card.cls">
            <header class="comm-radar-head">
              <div class="comm-radar-title">
                <span class="comm-radar-icon">{{ card.icon }}</span>
                <strong>{{ card.meta?.label }}</strong>
              </div>
              <span class="comm-count-pill" :class="card.hits.length ? card.cls : 'empty'">
                {{ card.hits.length }} 只触发
              </span>
            </header>
            <p class="comm-radar-proof">{{ card.meta?.horizon_text }}</p>
            <p class="comm-radar-rule">{{ card.meta?.rule }}</p>

            <div v-if="card.hits.length" class="comm-hit-list">
              <div v-for="h in card.visibleHits" :key="h.fut_code + ':' + h.ts_code"
                   class="comm-hit-row"
                   @click="openCommodity(h.fut_code, h.ts_code)"
                   :title="h.proof">
                <div class="comm-hit-left">
                  <span class="comm-hit-fut">{{ h.fut_name }} <small class="muted">2y {{ fmtPct0(h.fut_pct_2y) }}</small></span>
                  <span v-if="h.phys_label" class="comm-mini-tag" :class="sigBadgeCls(h.phys_tone || 'muted')" :title="(h.phys_summary || '') + ' · 全行业厂库/社库: UNKNOWN(未接入)'">
                    {{ h.oversupply_warn ? '⚠ 贴水压力慎追' : h.phys_label }}
                  </span>
                  <span class="comm-hit-arrow">→</span>
                  <a class="comm-hit-stock" @click.stop="openCompany(h.ts_code)">{{ h.stock_name }}</a>
                  <span v-if="hitSigBadge(h)" class="comm-mini-tag">{{ hitSigBadge(h) }}</span>
                  <span v-if="h.corr_20d !== null && h.corr_20d !== undefined" class="comm-mini-tag muted">r={{ h.corr_20d.toFixed(2) }}</span>
                </div>
                <div class="comm-hit-right">
                  <span v-if="h.valuation_odds !== null && h.valuation_odds !== undefined" class="muted">估{{ h.valuation_odds.toFixed(0) }}</span>
                  <span :class="retCls(h.s_ret20)">20d {{ fmtPct(h.s_ret20) }}</span>
                  <template v-if="data.show_future && (h.fwd5_ret !== null || h.fwd20_ret !== null)">
                    <span class="comm-fut-check" :class="retCls(h.fwd20_ret)">
                      后20d {{ fmtPct(h.fwd20_ret) }}
                    </span>
                  </template>
                </div>
              </div>
              <button v-if="card.hits.length > 6" type="button" class="btn ghost"
                      style="width:100%;margin-top:6px;padding:3px 8px;font-size:11.5px;"
                      @click="toggleRadarExpand(card.code)">
                {{ expandedRadar[card.code] ? '收起' : '展开全部 ' + card.hits.length + ' 只' }}
              </button>
            </div>
            <p v-else class="muted" style="font-size:12px;margin:8px 0 0;">当日暂无满足该严格实证条件的标的（严守纪律不硬凑）</p>
          </article>
        </div>

        <!-- 筛选条（品种大类 + 信号 + 关键词搜索） -->
        <div class="panel comm-filter-bar">
          <div class="comm-filter-row">
            <span class="comm-filter-label">周期板块</span>
            <button type="button" class="pill-btn" :class="{ active: commoditiesState.group === '' }"
                    @click="commoditiesState.group = ''">全部 ({{ data.total_commodities }})</button>
            <button v-for="g in data.groups" :key="g.group" type="button" class="pill-btn"
                    :class="{ active: commoditiesState.group === g.group }"
                    @click="commoditiesState.group = g.group">
              {{ g.group }} ({{ g.count }})
            </button>
          </div>
          <div class="comm-filter-row" style="margin-top:8px;">
            <span class="comm-filter-label">快捷筛选</span>
            <button v-for="f in SIGNAL_FILTERS" :key="f.key" type="button" class="pill-btn"
                    :class="{ active: commoditiesState.signalFilter === f.key }"
                    @click="commoditiesState.signalFilter = f.key">
              {{ f.label }}
            </button>
            <input v-model="commoditiesState.keyword"
                   type="search"
                   placeholder="搜品种或关联股（如 碳酸锂 / 紫金 / 多晶硅 / 生猪）…"
                   class="comm-search-input" />
          </div>
        </div>

        <!-- 8 大商品周期矩阵看板 -->
        <div v-if="!filteredGroups.length" class="panel muted" style="text-align:center;padding:28px;">
          当前筛选条件下暂无匹配的商品品种，点击「全部品种」恢复。
        </div>

        <section v-for="grp in filteredGroups" :key="grp.group" class="comm-group-section">
          <header class="comm-group-head">
            <h2>{{ grp.group }}</h2>
            <span class="muted">{{ grp.items.length }} 个主力连续品种</span>
          </header>

          <div class="comm-card-grid">
            <article v-for="c in grp.items" :key="c.fut_code"
                     class="panel comm-card"
                     :class="{
                       'comm-card-good': c.fut_signal_tone === 'good' || (c.pair_signal_codes || []).some(k => k !== 'HIGH_TOP_ESCAPE'),
                       'comm-card-bad': c.fut_signal_tone === 'bad' || (c.pair_signal_codes || []).includes('HIGH_TOP_ESCAPE'),
                     }"
                     @click="openCommodity(c.fut_code)">
              <header class="comm-card-top">
                <div>
                  <strong class="comm-name">{{ c.fut_name }}</strong>
                  <span class="comm-code">{{ c.fut_code }}</span>
                </div>
                <span class="comm-sig-badge" :class="sigBadgeCls(c.fut_signal_tone)">
                  {{ c.fut_signal_label }}
                </span>
              </header>

              <div class="comm-px-row">
                <div class="comm-px-main">
                  <span class="comm-px">{{ fmtPx(c.px) }}</span>
                  <small class="muted">{{ c.unit }}</small>
                </div>
                <div class="comm-rets">
                  <span :class="retCls(c.ret5)">5d {{ fmtPct(c.ret5) }}</span>
                  <span :class="retCls(c.ret20)">20d {{ fmtPct(c.ret20) }}</span>
                  <span :class="retCls(c.ret60)">60d {{ fmtPct(c.ret60) }}</span>
                </div>
              </div>

              <!-- 2年历史分位进度条 + 均线形态 -->
              <div class="comm-gauge-wrap">
                <div class="comm-gauge-meta">
                  <span>2年价位分位 <strong>{{ fmtPct0(c.pct_2y) }}</strong></span>
                  <span class="muted">{{ c.ma_state }}</span>
                </div>
                <div class="comm-gauge-track">
                  <div class="comm-gauge-fill"
                       :style="{
                         width: Math.max(3, Math.min(100, (c.pct_2y || 0) * 100)) + '%',
                         background: pctBarColor(c.pct_2y),
                       }" />
                </div>
              </div>

              <!-- 可交割库存与近端定价压力联合指标（非全社会总库存） -->
              <div v-if="c.phys_summary" class="comm-gauge-meta" style="margin-top:6px;font-size:11.5px;align-items:center;gap:6px;">
                <span class="comm-mini-tag" :class="sigBadgeCls(c.phys_tone || 'muted')"
                      :title="'交易所可交割仓单: ' + (c.deliverable_inventory_label || '–') + ' ｜ 近远月结构: ' + (c.near_term_pricing_label || '–') + ' ｜ 全行业厂库/社库: ' + (c.industry_inventory_label || '未知(未接入)')">
                  {{ c.phys_label || '中性/分歧' }}
                </span>
                <span class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" :title="c.phys_summary">
                  {{ c.phys_summary }}
                </span>
              </div>

              <!-- 映射周期股列表 -->
              <div class="comm-stocks-wrap">
                <span v-for="s in (c.stocks || []).slice(0, 6)" :key="s.ts_code"
                      class="comm-stock-chip"
                      :class="{
                        'chip-buy': stockHasBuy(c, s.ts_code),
                        'chip-bad': stockHasEscape(c, s.ts_code),
                      }"
                      :title="(s.mainbz_product || s.sw_l3) + ' · 主营' + (s.mainbz_rev_pct ?? '–') + '% · 股期相关 r=' + (s.corr_20d ?? '–')"
                      @click.stop="openCompany(s.ts_code)">
                  <span v-if="stockHasEscape(c, s.ts_code)">🚨</span>
                  <span v-else-if="stockHasBuy(c, s.ts_code)">★</span>
                  {{ s.stock_name }}
                  <small v-if="s.corr_20d !== null && s.corr_20d !== undefined && s.corr_20d > 0" class="chip-sub">
                    r{{ s.corr_20d.toFixed(2).replace('0.', '.') }}
                  </small>
                </span>
              </div>

              <p class="comm-impact-note">{{ c.impact_note }}</p>
            </article>
          </div>
        </section>
      </template>
    </section>
  `,
});
