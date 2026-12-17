/** 产业链机会总览：正在走强 / 刚刚启动 / 极低估安全垫 / 拥挤预警 / 上下游传导差。 */
import { defineComponent, onBeforeUnmount, onMounted, ref, toRefs, watch } from "vue";
import { api, isAbortError } from "../api";
import type { ChainNodeRow, ChainsOverview } from "../api";
import MarketRegimeBar from "../components/MarketRegimeBar";
import { navigate } from "../lib/router";
import { pct } from "../lib/format";
import { chainsState } from "../lib/viewState";

const STYLE_LABEL: Record<string, string> = {
  growth: "成长",
  cyclical: "周期",
  dividend: "高股息",
};

const ZONE_TONE: Record<string, string> = {
  风险预警区: "zone-risk",
  右侧机会区: "zone-right",
  左侧击球区: "zone-left",
  临界观察区: "zone-edge",
  趋势持有区: "zone-trend",
  常态观望: "zone-normal",
};

export default defineComponent({
  name: "ChainsView",
  components: { MarketRegimeBar },
  setup() {
    const data = ref<ChainsOverview | null>(null);
    const error = ref("");
    const { style } = toRefs(chainsState);
    let ac: AbortController | null = null;
    let shouldRestoreScroll = chainsState.scrollY > 0;

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        data.value = await api.chainsOverview(
          { style: style.value || undefined },
          ac.signal,
        );
        if (shouldRestoreScroll) {
          shouldRestoreScroll = false;
          const y = chainsState.scrollY;
          window.requestAnimationFrame(() => window.scrollTo(0, y));
        }
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => {
      chainsState.scrollY = window.scrollY;
      ac?.abort();
    });
    watch(style, load);

    function openChain(chainId: string) {
      navigate("chain", chainId);
    }
    function openNode(chainId: string, nodeId: string) {
      navigate("node", `${chainId}:${nodeId}`);
    }
    function openCompany(code: string) {
      navigate("company", code);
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

    return {
      data, error, style, load, openChain, openNode, openCompany,
      pct, pct0, retCls, zoneCls, STYLE_LABEL,
    };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>产业链地图 · 细分机会总览</h1>
          <p class="sub">
            覆盖 A 股核心大产业链与上/中/下游细分环节 · 每日自动监测走强、刚启动、极低估、拥挤与上下游传导差
          </p>
        </div>
        <div class="head-meta" v-if="data">
          <span>锚点 {{ data.anchor_date }}</span>
          <span>{{ data.total_chains }} 条产业链 · {{ data.total_nodes }} 个细分环节</span>
          <span class="tag" :class="data.oos_label ? 'tag-burn' : 'tag-is'">{{ data.oos_label || 'IS 段' }}</span>
        </div>
      </header>

      <div class="filters">
        <label>风格筛选
          <select v-model="style">
            <option value="">全部产业链</option>
            <option value="growth">成长主线</option>
            <option value="cyclical">周期涨价</option>
            <option value="dividend">红利防御</option>
          </select>
        </label>
        <button class="btn ghost" type="button" @click="load">刷新</button>
      </div>

      <div v-if="error" class="panel danger">加载失败：{{ error }} <button class="btn" @click="load">重试</button></div>

      <template v-if="data">
        <MarketRegimeBar v-if="data.market_regime" :regime="data.market_regime" :slim="true" />
        <div v-if="data.transmission_radar && data.transmission_radar.length" class="panel" style="padding:11px 15px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <strong style="font-size:13.5px;">★ 产业链上游传导补涨雷达（5年实证：20日胜率 60.7%~61.7% · 中位 +2.3% · 60日 P75 +16.8%）</strong>
            <span class="tag tag-is">今日命中 {{ data.transmission_radar.length }} 个滞涨环节</span>
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:8px;">
            <button v-for="tr in data.transmission_radar" :key="tr.chain_id + ':' + tr.node_id"
                    type="button" class="btn ghost"
                    style="text-align:left;padding:8px 10px;display:flex;flex-direction:column;gap:4px;"
                    @click="openNode(tr.chain_id, tr.node_id)">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <strong>{{ tr.node_name }}</strong>
                <span class="muted" style="font-size:11.5px;">{{ tr.chain_name }}</span>
                <span class="pill ok" style="padding:1px 6px;font-size:11px;">{{ tr.signal.label }}</span>
              </div>
              <span style="font-size:11.5px;color:var(--ink-2);">{{ tr.signal.reason }}</span>
              <span class="muted" style="font-size:11px;">{{ tr.signal.summary }}</span>
            </button>
          </div>
        </div>
        <div class="chain-hl-grid">
          <div class="panel">
            <h2>冰点抄底 & 左侧止跌试错环节（7年实证）</h2>
            <p class="hint-line">空间跌透或低估缩量止跌的细分环节（资金逆势流入标为 ★黄金冰点），点击直达环节详情。</p>
            <ul class="board-list" v-if="data.rhythm_radar && (data.rhythm_radar.capitulation_nodes.length || data.rhythm_radar.left_trial_nodes.length)">
              <li v-for="n in [...data.rhythm_radar.capitulation_nodes, ...data.rhythm_radar.left_trial_nodes]" :key="'cap-' + n.chain_id + ':' + n.node_id"
                  @click="openNode(n.chain_id, n.node_id)">
                <div class="bl-main">
                  <span class="bl-name">{{ n.node_name }}</span>
                  <span class="bl-tag">{{ n.chain_name }} · {{ n.stage_label }}</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill ok">{{ n.rhythm_code === 'GOLDEN_CAPITULATION' ? '★ 黄金冰点' : n.rhythm_label }}</span>
                  <span v-if="n.fwd5_ret !== undefined && n.fwd5_ret !== null" class="pill" :class="retCls(n.fwd5_ret)">
                    后5日 {{ pct(n.fwd5_ret) }}
                  </span>
                  <span v-if="n.fwd20_ret !== undefined && n.fwd20_ret !== null" class="pill" :class="retCls(n.fwd20_ret)">
                    后20日 {{ pct(n.fwd20_ret) }}
                  </span>
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                  <span class="pill">PB分位 {{ pct0(n.q_pb) }}</span>
                </div>
              </li>
            </ul>
            <p v-else class="muted">当前筛选下无细分环节触发冰点抄底或左侧试错。</p>
          </div>

          <div class="panel">
            <h2>急涨乖离 · 禁追反弹环节（防吃面预警）</h2>
            <p class="hint-line">5日急涨 ≥8% 或偏离 MA20 ≥6%，7年实证5日暴跌踩雷率翻倍，严禁追阳线、等回踩。</p>
            <ul class="board-list" v-if="data.rhythm_radar && data.rhythm_radar.overheat_nodes.length">
              <li v-for="n in data.rhythm_radar.overheat_nodes" :key="'ovh-' + n.chain_id + ':' + n.node_id"
                  @click="openNode(n.chain_id, n.node_id)">
                <div class="bl-main">
                  <span class="bl-name">{{ n.node_name }}</span>
                  <span class="bl-tag">{{ n.chain_name }} · {{ n.stage_label }}</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill warn-cell">急涨乖离·等回踩</span>
                  <span v-if="n.fwd5_ret !== undefined && n.fwd5_ret !== null" class="pill" :class="retCls(n.fwd5_ret)">
                    后5日 {{ pct(n.fwd5_ret) }}
                  </span>
                  <span v-if="n.fwd20_ret !== undefined && n.fwd20_ret !== null" class="pill" :class="retCls(n.fwd20_ret)">
                    后20日 {{ pct(n.fwd20_ret) }}
                  </span>
                  <span class="pill" :class="retCls(n.ret5)">5日 {{ pct(n.ret5) }}</span>
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                </div>
              </li>
            </ul>
            <p v-else class="muted">当前筛选下无细分环节触发急涨乖离。</p>
          </div>

          <div class="panel">
            <h2>正在走强（20日领涨 · 站稳 MA20）</h2>
            <p class="hint-line">趋势向上且涨幅靠前的细分环节，点击直达环节详情。</p>
            <ul class="board-list" v-if="data.highlights.strengthening.length">
              <li v-for="n in data.highlights.strengthening" :key="n.chain_id + ':' + n.node_id"
                  @click="openNode(n.chain_id, n.node_id)">
                <div class="bl-main">
                  <span class="bl-name">{{ n.node_name }}</span>
                  <span class="bl-tag">{{ n.chain_name }} · {{ n.stage_label }}</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                  <span class="pill">广度 {{ pct0(n.above_ma20_ratio) }}</span>
                  <span class="pill">拥挤 {{ pct0(n.q_amt_share) }}</span>
                  <span class="pill">{{ n.zone_label }}</span>
                </div>
              </li>
            </ul>
            <p v-else class="muted">当前无明显走强环节。</p>
          </div>

          <div class="panel">
            <h2>刚刚启动（右侧转强 · 未拥挤）</h2>
            <p class="hint-line">趋势刚转强且成交拥挤度未过热，或进入右侧机会区。</p>
            <ul class="board-list" v-if="data.highlights.starting.length">
              <li v-for="n in data.highlights.starting" :key="n.chain_id + ':' + n.node_id"
                  @click="openNode(n.chain_id, n.node_id)">
                <div class="bl-main">
                  <span class="bl-name">{{ n.node_name }}</span>
                  <span class="bl-tag">{{ n.chain_name }}</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill" :class="retCls(n.ret5)">5日 {{ pct(n.ret5) }}</span>
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                  <span class="pill">机会 {{ n.opportunity_readiness.toFixed(0) }}%</span>
                  <span class="pill ok">{{ n.zone_label }}</span>
                </div>
              </li>
            </ul>
            <p v-else class="muted">当前无刚启动环节。</p>
          </div>

          <div class="panel">
            <h2>极低估安全垫（PB 历史底部）</h2>
            <p class="hint-line">估值处于近 1 年低分位，适合放入左侧观察名单。</p>
            <ul class="board-list" v-if="data.highlights.deep_value.length">
              <li v-for="n in data.highlights.deep_value" :key="n.chain_id + ':' + n.node_id"
                  @click="openNode(n.chain_id, n.node_id)">
                <div class="bl-main">
                  <span class="bl-name">{{ n.node_name }}</span>
                  <span class="bl-tag">{{ n.chain_name }}</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill ok">PB分位 {{ pct0(n.q_pb) }}</span>
                  <span class="pill">冷清 {{ pct0(n.q_amt_share) }}</span>
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                  <span class="pill">{{ n.zone_label }}</span>
                </div>
              </li>
            </ul>
            <p v-else class="muted">当前无极低估环节。</p>
          </div>

          <div class="panel">
            <h2>拥挤预警 & 上下游传导差</h2>
            <p class="hint-line">高拥挤方向提示禁追高；下方列出滞后上游的潜在补涨环节。</p>
            <ul class="board-list" v-if="data.highlights.crowded.length">
              <li v-for="n in data.highlights.crowded.slice(0, 4)" :key="'c-' + n.chain_id + ':' + n.node_id"
                  @click="openNode(n.chain_id, n.node_id)">
                <div class="bl-main">
                  <span class="bl-name">{{ n.node_name }}</span>
                  <span class="bl-tag">风险度 {{ n.risk_level.toFixed(0) }}% · 禁追高</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill">拥挤 {{ pct0(n.q_amt_share) }}</span>
                  <span class="pill" :class="retCls(n.ret20)">20日 {{ pct(n.ret20) }}</span>
                  <span class="pill">{{ n.zone_label }}</span>
                </div>
              </li>
            </ul>
            <div v-if="data.highlights.transmission.length" style="margin-top:8px;">
              <div class="light-group-label">上下游滞涨传导（上游涨、本环节暂落后）</div>
              <ul class="board-list">
                <li v-for="n in data.highlights.transmission.slice(0, 4)" :key="'t-' + n.chain_id + ':' + n.node_id"
                    @click="openNode(n.chain_id, n.node_id)">
                  <div class="bl-main">
                    <span class="bl-name">{{ n.node_name }}</span>
                    <span class="bl-tag">{{ n.chain_name }}</span>
                  </div>
                  <div class="muted" style="margin-top:3px;">{{ n.transmission_note }}</div>
                </li>
              </ul>
            </div>
          </div>
        </div>

        <div class="panel">
          <h2>全市场核心产业链总览（点击卡片进入「上游 → 中游 → 下游」产业链地图）</h2>
          <div class="card-grid">
            <article v-for="ch in data.chains" :key="ch.chain_id"
                     class="cockpit-card" :class="zoneCls(ch.zone_label)"
                     @click="openChain(ch.chain_id)">
              <header class="card-head">
                <div class="card-title">
                  <strong>{{ ch.chain_name }}</strong>
                  <span class="badge-style">{{ STYLE_LABEL[ch.style] || ch.style }}</span>
                  <span class="badge-lv">{{ ch.node_count }} 环节 · {{ ch.stock_count }} 股</span>
                </div>
                <span class="zone-pill" :class="zoneCls(ch.zone_label)">{{ ch.zone_label }}</span>
              </header>
              <p class="muted" style="margin:2px 0 4px;">{{ ch.summary }}</p>
              <div class="bl-metrics">
                <span class="pill" :class="retCls(ch.ret5)">5日 {{ pct(ch.ret5) }}</span>
                <span class="pill" :class="retCls(ch.ret20)">20日 {{ pct(ch.ret20) }}</span>
                <span class="pill" :class="retCls(ch.ret60)">60日 {{ pct(ch.ret60) }}</span>
                <span class="pill">广度 {{ pct0(ch.above_ma20_ratio) }}</span>
                <span class="pill">PB分位 {{ pct0(ch.q_pb) }}</span>
                <span class="pill">拥挤 {{ pct0(ch.q_amt_share) }}</span>
              </div>
              <div class="chain-node-chips" v-if="ch.nodes_brief && ch.nodes_brief.length">
                <span v-for="nb in ch.nodes_brief" :key="nb.node_id" class="watch-item"
                      @click.stop="openNode(ch.chain_id, nb.node_id)">
                  {{ nb.node_name }}
                  <i :class="retCls(nb.ret20)">{{ pct(nb.ret20) }}</i>
                </span>
              </div>
            </article>
          </div>
        </div>
      </template>
      <div v-else-if="!error" class="muted">加载中…</div>
    </section>
  `,
});
