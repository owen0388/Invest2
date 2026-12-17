/** 模块 0（首页）：每日机会与风险驾驶舱（纯板块口径）。透明 5+4 规则 + 7 年实证节奏并列分区。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, toRefs } from "vue";
import { api } from "../api";
import type { Cockpit, CockpitBoard, CockpitStats, ZoneStat } from "../api";
import MarketRegimeBar from "../components/MarketRegimeBar";
import { navigate } from "../lib/router";
import { cockpitState } from "../lib/viewState";

const STYLE_LABEL: Record<string, string> = {
  cyclical: "周期",
  dividend: "高股息",
  growth: "成长",
};

const ZONE_TONE: Record<string, string> = {
  黄金极限抄底: "zone-left",
  左侧止跌试错: "zone-trend",
  急涨乖离禁追: "zone-risk",
  风险预警区: "zone-risk",
  右侧机会区: "zone-right",
  左侧击球区: "zone-left",
  临界观察区: "zone-edge",
  趋势持有区: "zone-trend",
  常态观望: "zone-normal",
};

export default defineComponent({
  name: "CockpitView",
  components: { MarketRegimeBar },
  setup() {
    const data = ref<Cockpit | null>(null);
    const stats = ref<CockpitStats | null>(null);
    const error = ref("");
    const { caliber, level, style, execOnly, open, showAll } = toRefs(cockpitState);
    let shouldRestoreScroll = cockpitState.scrollY > 0;

    async function load() {
      error.value = "";
      try {
        data.value = await api.cockpit({
          caliber: caliber.value,
          level: level.value,
          style: style.value || undefined,
          executable_only: execOnly.value ? true : undefined,
        });
        if (shouldRestoreScroll) {
          shouldRestoreScroll = false;
          const y = cockpitState.scrollY;
          window.requestAnimationFrame(() => window.scrollTo(0, y));
        }
      } catch (e) {
        error.value = (e as Error).message;
      }
    }

    async function loadStats() {
      try {
        stats.value = await api.cockpitStats();
      } catch {
        stats.value = null;
      }
    }

    onMounted(() => {
      load();
      loadStats();
    });
    onBeforeUnmount(() => {
      cockpitState.scrollY = window.scrollY;
    });

    function statOf(zone: string): ZoneStat | null {
      const z = stats.value?.shadow?.zones?.find((x) => x.zone_label === zone);
      return z || null;
    }

    function statBadge(zone: string): string {
      const s = stats.value?.shadow;
      const z = statOf(zone);
      if (!s) return "活体胜率加载中";
      if (!z || z.status !== "ok" || !z.n_20d) {
        return `活体胜率积累中（起算 ${s.start}，已累计 ${s.days} 日 / ${z ? z.n : 0} 样本）`;
      }
      return `20日胜率 ${(z.win_rate_20d! * 100).toFixed(1)}% / 赔率 ${
        z.odds_20d === null ? "–" : z.odds_20d.toFixed(2)
      }（n=${z.n_20d}）`;
    }

    function toggle(zone: string) {
      open.value = { ...open.value, [zone]: !open.value[zone] };
    }

    function expand(zone: string) {
      showAll.value = { ...showAll.value, [zone]: !showAll.value[zone] };
    }

    function visible(zone: string, boards: CockpitBoard[]): CockpitBoard[] {
      if (showAll.value[zone] || open.value[zone]) return boards;
      return boards.slice(0, 8);
    }

    function hiddenCount(zone: string, boards: CockpitBoard[]): number {
      if (showAll.value[zone] || open.value[zone]) return 0;
      return Math.max(0, boards.length - 8);
    }

    function openBoard(row: CockpitBoard) {
      navigate("board", row.board_id);
    }

    function pct1(v: number | null | undefined): string {
      if (v === null || v === undefined || Number.isNaN(v)) return "–";
      return `${(v * 100).toFixed(1)}%`;
    }

    // 所有 9 个并列分区统一使用同一份已筛选板块数据与同一张板块卡片模板
    const allZones = computed(() => {
      const d = data.value;
      if (!d) return [] as { key: string; zone_label: string; zone_subtitle: string; badge: string; tone: string; count: number; boards: CockpitBoard[] }[];
      const rr = d.rhythm_radar;
      const empZones = rr
        ? [
            {
              key: "黄金极限抄底",
              zone_label: "黄金 / 极限冰点抄底区",
              zone_subtitle: "空间跌透 + 极度冰点（主力资金逆势净流入标为 ★黄金冰点，7年20日胜率 86.6%）",
              badge: "7年实证：20日胜率 75%~87% / 均收 +7%~+11%",
              tone: "zone-left",
              count: rr.capitulation_boards.length,
              boards: rr.capitulation_boards,
            },
            {
              key: "左侧止跌试错",
              zone_label: "左侧止跌试错区",
              zone_subtitle: "低估缩量 + 初现止跌拐头且未急涨（7年实证5日大跌踩雷率仅 5.6%）",
              badge: "7年实证：5日踩雷率 5.6% / 60日盈亏比 2.42:1",
              tone: "zone-trend",
              count: rr.left_trial_boards.length,
              boards: rr.left_trial_boards,
            },
            {
              key: "急涨乖离禁追",
              zone_label: "急涨乖离 · 禁追反弹预警区",
              zone_subtitle: "5日急涨 ≥8% 或偏离 MA20 ≥6%（7年实证5日大跌踩雷率 15.8%），严禁追阳线",
              badge: "7年实证：5日踩雷率 15.8% / 60日盈亏比 0.68:1",
              tone: "zone-risk",
              count: rr.overheat_boards.length,
              boards: rr.overheat_boards,
            },
          ]
        : [];
      const baseZones = d.zones.map((g) => ({
        key: g.zone_label,
        zone_label: g.zone_label,
        zone_subtitle: g.zone_subtitle,
        badge: statBadge(g.zone_label),
        tone: ZONE_TONE[g.zone_label] || "zone-normal",
        count: g.count,
        boards: g.boards,
      }));
      return [...empZones, ...baseZones];
    });

    const chips = computed(() => {
      const c = data.value?.counts || {};
      const rr = data.value?.rhythm_radar;
      return [
        { key: "黄金极限抄底", label: "冰点抄底", n: rr?.capitulation_boards?.length ?? 0 },
        { key: "左侧止跌试错", label: "左侧试错", n: rr?.left_trial_boards?.length ?? 0 },
        { key: "急涨乖离禁追", label: "急涨禁追", n: rr?.overheat_boards?.length ?? 0 },
        { key: "右侧机会区", label: "右侧机会", n: c["右侧机会区"] ?? 0 },
        { key: "左侧击球区", label: "左侧击球", n: c["左侧击球区"] ?? 0 },
        { key: "风险预警区", label: "风险预警", n: c["风险预警区"] ?? 0 },
        { key: "临界观察区", label: "临界观察", n: c["临界观察区"] ?? 0 },
        { key: "趋势持有区", label: "趋势持有", n: c["趋势持有区"] ?? 0 },
        { key: "常态观望", label: "常态观望", n: c["常态观望"] ?? 0 },
      ];
    });

    const marketText = computed(() => {
      const m = data.value?.market_state;
      if (!m || !m.state || m.state === "unknown") return "大盘状态未知";
      const t = m.trend60 === null ? "–" : `${(m.trend60 * 100).toFixed(1)}%`;
      return m.state === "trend_bull" ? `大盘趋势偏多（000985 60日 ${t}）` : `大盘趋势偏空（000985 60日 ${t}）`;
    });

    function openBoardId(boardId: string) {
      navigate("board", boardId);
    }

    function openCompany(tsCode: string) {
      navigate("company", tsCode);
    }

    function openRadarItem(item: { kind: string; id: string }) {
      if (item.kind === "board") navigate("board", item.id);
      else if (item.kind === "node") navigate("node", item.id);
      else navigate("company", item.id);
    }

    function pct0(v: number | null | undefined): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      const val = Math.abs(v) < 0.0005 ? 0 : v * 100;
      return `${val.toFixed(0)}%`;
    }

    function jumpZone(zoneKey: string) {
      const el = document.getElementById("zone-" + zoneKey);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    return {
      data, stats, error, caliber, level, style, execOnly,
      load, toggle, expand, visible, hiddenCount, openBoard, openBoardId, openCompany, openRadarItem, jumpZone,
      pct1, pct0, chips, allZones, marketText, STYLE_LABEL, ZONE_TONE, open, showAll,
    };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>每日机会与风险驾驶舱</h1>
          <p class="sub">
            透明 5+4 规则 + 7 年实证节奏（纯板块视角，按下方筛选栏实时联动；产业链请看「产业链地图」，个股请看「个股全榜」）
          </p>
        </div>
        <div class="head-meta" v-if="data">
          <span>{{ marketText }}</span>
          <span>锚点 {{ data.anchor_date }}</span>
          <span>{{ data.executable_boards }}/{{ data.total }} 个当前板块有可执行 ETF</span>
          <span class="tag" :class="data.oos_label ? 'tag-burn' : 'tag-is'">
            {{ data.oos_label || 'IS 段' }}
          </span>
        </div>
      </header>

      <div v-if="error" class="panel danger">
        加载失败：{{ error }} <button class="btn" @click="load">重试</button>
      </div>

      <template v-if="data">
        <MarketRegimeBar v-if="data.market_regime" :regime="data.market_regime" />

        <div v-if="data.action_brief" class="panel" style="padding:11px 15px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <strong style="font-size:14px;">今日 5 秒一键行动摘要</strong>
              <span class="zone-pill" :class="'zone-' + (data.action_brief.position_tone || 'normal')">
                建议总仓位 {{ data.action_brief.position_range }}
              </span>
              <span class="muted" style="font-size:12.5px;">{{ data.action_brief.position_label }}</span>
            </div>
            <span class="tag">{{ data.action_brief.anchor_date }}</span>
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;font-size:12.5px;">
            <div>
              <div class="muted" style="font-size:11.5px;margin-bottom:4px;">优先关注 · 可执行 ETF 板块（含多周期实证胜率）</div>
              <div v-if="data.action_brief.top_etfs.length" style="display:flex;flex-wrap:wrap;gap:6px;">
                <button v-for="e in data.action_brief.top_etfs" :key="e.board_id"
                        type="button" class="btn ghost"
                        :title="e.win_hint"
                        style="padding:4px 8px;font-size:12px;display:inline-flex;align-items:center;gap:5px;"
                        @click="openBoardId(e.board_id)">
                  <strong>{{ e.board_name }}</strong>
                  <span class="mono-note">{{ e.etf_code }}</span>
                  <span class="pill ok" style="padding:1px 5px;font-size:11px;">{{ e.rhythm_label }}</span>
                </button>
              </div>
              <div v-if="data.action_brief.top_etfs.length" class="muted" style="font-size:11px;margin-top:4px;">
                {{ data.action_brief.top_etfs[0].board_name }}：{{ data.action_brief.top_etfs[0].win_hint }}
              </div>
              <span v-else class="muted">当前无高胜率可执行 ETF 候选</span>
            </div>
            <div>
              <div class="muted" style="font-size:11.5px;margin-bottom:4px;">抄底型 · 「★黄金冰点」个股（剔ST/排雷/孤立跌）</div>
              <div v-if="data.action_brief.top_stocks.length" style="display:flex;flex-wrap:wrap;gap:6px;">
                <button v-for="s in data.action_brief.top_stocks" :key="s.ts_code"
                        type="button" class="btn ghost"
                        style="padding:4px 8px;font-size:12px;display:inline-flex;align-items:center;gap:5px;"
                        @click="openCompany(s.ts_code)">
                  <strong>{{ s.name }}</strong>
                  <span class="mono-note">Q{{ s.quintile }}</span>
                  <span class="pill ok" style="padding:1px 5px;font-size:11px;">{{ s.board_sync_tag }}</span>
                </button>
              </div>
              <span v-else class="muted">今日无满足流动性与共振条件的黄金冰点个股</span>
            </div>
            <div>
              <div class="muted" style="font-size:11.5px;margin-bottom:4px;">趋势型 · 「★优选右侧」个股（缩量回踩/低位领涨/MA60）</div>
              <div v-if="data.action_brief.top_prime_right_stocks && data.action_brief.top_prime_right_stocks.length" style="display:flex;flex-wrap:wrap;gap:6px;">
                <button v-for="p in data.action_brief.top_prime_right_stocks" :key="p.ts_code"
                        type="button" class="btn ghost"
                        :title="p.prime_right_horizons"
                        style="padding:4px 8px;font-size:12px;display:inline-flex;align-items:center;gap:5px;"
                        @click="openCompany(p.ts_code)">
                  <strong>{{ p.name }}</strong>
                  <span class="pill ok" style="padding:1px 5px;font-size:11px;background:rgba(37,99,235,0.12);color:#1d4ed8;">{{ p.prime_right_tag }}</span>
                </button>
              </div>
              <div v-if="data.action_brief.top_prime_right_stocks && data.action_brief.top_prime_right_stocks.length" class="muted" style="font-size:11px;margin-top:4px;">
                多周期参考：{{ data.action_brief.top_prime_right_stocks[0].prime_right_horizons }}
              </div>
              <span v-else class="muted">今日无缩量回踩/中线MA60优选右侧个股</span>
            </div>
            <div>
              <div class="muted" style="font-size:11.5px;margin-bottom:4px;">红牌禁追 / 逢高止盈区（急涨乖离）</div>
              <div v-if="data.action_brief.avoid_boards.length" style="display:flex;flex-wrap:wrap;gap:6px;">
                <button v-for="a in data.action_brief.avoid_boards" :key="a.board_id"
                        type="button" class="btn ghost"
                        style="padding:4px 8px;font-size:12px;border-color:rgba(192,57,43,0.35);color:#c0392b;"
                        @click="openBoardId(a.board_id)">
                  {{ a.board_name }}
                </button>
              </div>
              <span v-else class="muted">当前无板块触发急涨禁追红牌</span>
            </div>
          </div>

          <div v-if="data.action_brief.strategy_radar && data.action_brief.strategy_radar.length"
               style="margin-top:10px;padding-top:9px;border-top:1px dashed var(--line);display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;font-size:12px;">
            <div v-for="grp in data.action_brief.strategy_radar" :key="grp.key">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:3px;">
                <strong style="font-size:12px;">{{ grp.title }}</strong>
                <span class="muted" style="font-size:11px;">今日 {{ grp.total }} 只/个</span>
              </div>
              <div class="muted" style="font-size:11px;margin-bottom:4px;">{{ grp.stats }}</div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">
                <button v-for="it in grp.items" :key="grp.key + ':' + it.id"
                        type="button" class="btn ghost"
                        style="padding:3px 7px;font-size:11.5px;display:inline-flex;align-items:center;gap:4px;"
                        @click="openRadarItem(it)">
                  <strong>{{ it.name }}</strong>
                  <span v-if="it.sub" class="mono-note">{{ it.sub }}</span>
                </button>
              </div>
            </div>
          </div>
        </div>

        <div class="chip-row">
          <button v-for="c in chips" :key="c.key" type="button" class="zone-chip"
                  :class="ZONE_TONE[c.key]" @click="jumpZone(c.key)">
            <span class="zone-chip-label">{{ c.label }}</span>
            <strong>{{ c.n }}</strong>
          </button>
        </div>

        <div class="filter-bar">
          <label>口径
            <select v-model="caliber" @change="load">
              <option value="sw_upper_bound">申万（上界口径）</option>
              <option value="csi_exact">中证（精确口径）</option>
            </select>
          </label>
          <label>层级
            <select v-model="level" @change="load">
              <option value="L2">二级行业</option>
              <option value="L1">一级行业</option>
            </select>
          </label>
          <label>风格
            <select v-model="style" @change="load">
              <option value="">全部</option>
              <option value="cyclical">周期</option>
              <option value="dividend">高股息</option>
              <option value="growth">成长</option>
            </select>
          </label>
          <label class="switch">
            <input type="checkbox" v-model="execOnly" @change="load" />
            仅看有可执行 ETF
          </label>
          <span class="filter-hint">当前 {{ data.total }} 个板块（所有 9 个分区同步按筛选条件变化）</span>
        </div>

        <div v-for="g in allZones" :key="g.key" :id="'zone-' + g.key" class="zone-block">
          <div class="zone-head" :class="g.tone" @click="toggle(g.key)">
            <div class="zone-title">
              <span class="zone-dot"></span>
              <strong>{{ g.zone_label }}</strong>
              <span class="zone-sub">{{ g.zone_subtitle }}</span>
            </div>
            <div class="zone-right-side">
              <span class="zone-count">{{ g.count }}</span>
              <span class="zone-badge">{{ g.badge }}</span>
              <span class="zone-chevron">{{ open[g.key] ? '收起' : '展开' }}</span>
            </div>
          </div>

          <div class="card-grid" v-if="g.count > 0">
            <article v-for="b in visible(g.key, g.boards)" :key="g.key + ':' + b.board_id"
                     class="cockpit-card" :class="g.tone"
                     @click="openBoard(b)">
              <header class="card-head">
                <div class="card-title">
                  <strong>{{ b.board_name }}</strong>
                  <span class="badge-style">{{ STYLE_LABEL[b.style] || b.style }}</span>
                  <span class="badge-lv">{{ b.level }}</span>
                  <span v-if="b.strategy_signals && b.strategy_signals.length" class="pill ok"
                        :title="b.strategy_signals[0].reason + ' | ' + b.strategy_signals[0].summary"
                        style="background:rgba(21,128,61,0.14);color:#15803d;font-weight:700;">{{ b.strategy_signals[0].label }}</span>
                  <span v-else-if="b.is_prime_left" class="pill ok" style="background:rgba(21,128,61,0.14);color:#15803d;font-weight:700;">★ 优选左侧</span>
                  <span v-else-if="b.is_prime_right" class="pill ok" :title="b.prime_right_horizons || ''"
                        style="background:rgba(37,99,235,0.12);color:#1d4ed8;font-weight:700;">{{ b.prime_right_tag || '★ 优选右侧' }}</span>
                  <span v-else-if="b.rhythm_label" class="pill"
                        :class="b.rhythm_code === 'SHORT_OVERHEAT' ? 'warn-cell'
                          : (b.rhythm_code === 'GOLDEN_CAPITULATION' || b.rhythm_code === 'CAPITULATION' || b.rhythm_code === 'LEFT_TRIAL') ? 'ok' : ''">
                    {{ b.rhythm_code === 'GOLDEN_CAPITULATION' ? '★ 黄金冰点' : b.rhythm_label }}
                  </span>
                </div>
                <span class="badge-pool" v-if="b.in_pool">W-buffer 持仓</span>
                <span class="badge-pool ghost" v-else-if="b.weeks_in_pool > 0">在池 {{ b.weeks_in_pool }} 周</span>
              </header>

              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:-2px 0 6px;font-size:11.5px;">
                <span v-if="b.q_pb !== null && b.q_pb !== undefined" class="tag">PB分位 {{ pct0(b.q_pb) }}</span>
                <span v-if="b.q_amt_share !== null && b.q_amt_share !== undefined" class="tag">拥挤 {{ pct0(b.q_amt_share) }}</span>
                <span v-if="b.above_ma20_ratio !== null && b.above_ma20_ratio !== undefined" class="tag">广度 {{ pct0(b.above_ma20_ratio) }}</span>
                <span v-if="b.q_mf !== null && b.q_mf !== undefined" class="tag">主力 {{ pct0(b.q_mf) }}</span>
              </div>

              <div v-if="b.fwd5_ret !== undefined && b.fwd5_ret !== null"
                   style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:-2px 0 6px;font-size:11.5px;">
                <span class="tag tag-shadow">后续实测</span>
                <span :class="(b.fwd5_ret ?? 0) >= 0 ? 'up' : 'down'" style="font-weight:600;">
                  T+5 {{ ((b.fwd5_ret ?? 0) * 100 >= 0 ? '+' : '') + ((b.fwd5_ret ?? 0) * 100).toFixed(1) }}%
                </span>
                <span v-if="b.fwd20_ret !== undefined && b.fwd20_ret !== null"
                      :class="(b.fwd20_ret ?? 0) >= 0 ? 'up' : 'down'" style="font-weight:600;">
                  · T+20 {{ ((b.fwd20_ret ?? 0) * 100 >= 0 ? '+' : '') + ((b.fwd20_ret ?? 0) * 100).toFixed(1) }}%
                </span>
              </div>

              <div class="bar-row">
                <span class="bar-label">机会度</span>
                <div class="bar"><div class="bar-fill opp" :style="{ width: b.opportunity_readiness + '%' }"></div></div>
                <span class="bar-val">{{ b.opportunity_readiness.toFixed(0) }}%</span>
              </div>
              <div class="bar-row">
                <span class="bar-label">风险度</span>
                <div class="bar"><div class="bar-fill risk" :style="{ width: b.risk_level + '%' }"></div></div>
                <span class="bar-val">{{ b.risk_level.toFixed(0) }}%</span>
              </div>

              <div class="etf-line">
                <span v-if="b.executable" class="etf-ok">
                  可执行 · {{ b.etf_code }} {{ b.etf_name }}（重合 {{ pct1(b.overlap) }}）
                </span>
                <span v-else class="etf-no">不可执行 · 无映射 ETF（按现金）</span>
              </div>

              <p class="say met"><span>已达标</span>{{ b.met_conditions }}</p>
              <p class="say miss"><span>差什么</span>{{ b.missing_conditions }}</p>
              <p class="say wait"><span>等什么</span>{{ b.wait_for_trigger }}</p>
            </article>
          </div>
          <div v-if="g.count === 0 && open[g.key]" class="empty-note">当前筛选条件下无板块落入该区。</div>

          <button v-if="hiddenCount(g.key, g.boards) > 0" type="button" class="btn-more"
                  @click="expand(g.key)">
            展开其余 {{ hiddenCount(g.key, g.boards) }} 个板块
          </button>
          <button v-else-if="showAll[g.key] && g.count > 8" type="button" class="btn-more"
                  @click="expand(g.key)">
            收起至前 8 个
          </button>
        </div>

        <div class="panel foot-note">
          <strong>口径与纪律</strong>：{{ data.cockpit_note }} {{ data.zone_rule_note }}
        </div>
      </template>
      <div v-else-if="!error" class="muted">加载中…</div>
    </section>
  `,
});
