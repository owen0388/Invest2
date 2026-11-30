/** 模块 0（首页）：每日机会与风险驾驶舱。透明 5+4 规则，非黑盒评分。 */
import { computed, defineComponent, onMounted, ref } from "vue";
import { api } from "../api";
import type { Cockpit, CockpitBoard, CockpitStats, ZoneStat } from "../api";
import { navigate } from "../lib/router";

const STYLE_LABEL: Record<string, string> = {
  cyclical: "周期",
  dividend: "高股息",
  growth: "成长",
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
  name: "CockpitView",
  setup() {
    const data = ref<Cockpit | null>(null);
    const stats = ref<CockpitStats | null>(null);
    const error = ref("");
    const caliber = ref("sw_upper_bound");
    const level = ref("L2");
    const style = ref("");
    const execOnly = ref(false);
    const open = ref<Record<string, boolean>>({});
    const showAll = ref<Record<string, boolean>>({});

    async function load() {
      error.value = "";
      try {
        data.value = await api.cockpit({
          caliber: caliber.value,
          level: level.value,
          style: style.value || undefined,
          executable_only: execOnly.value ? true : undefined,
        });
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

    const chips = computed(() => {
      const c = data.value?.counts || {};
      return [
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

    function jumpZone(zoneLabel: string) {
      const el = document.getElementById("zone-" + zoneLabel);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    return {
      data, stats, error, caliber, level, style, execOnly,
      load, statBadge, toggle, expand, visible, hiddenCount, openBoard, jumpZone,
      pct1, chips, marketText, STYLE_LABEL, ZONE_TONE, open, showAll,
    };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>每日机会与风险驾驶舱</h1>
          <p class="sub">
            透明 5+4 规则：机会度 = 5 条机会条件通过数 × 20%，风险度 = 4 条红牌触发数 × 25%
            · 没有黑盒总分，也不预测收益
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
          <span class="filter-hint">当前 {{ data.total }} 个板块（默认申万二级细分行业）</span>
        </div>

        <div v-for="g in data.zones" :key="g.zone_label" :id="'zone-' + g.zone_label" class="zone-block">
          <div class="zone-head" :class="ZONE_TONE[g.zone_label]" @click="toggle(g.zone_label)">
            <div class="zone-title">
              <span class="zone-dot"></span>
              <strong>{{ g.zone_label }}</strong>
              <span class="zone-sub">{{ g.zone_subtitle }}</span>
            </div>
            <div class="zone-right-side">
              <span class="zone-count">{{ g.count }}</span>
              <span class="zone-badge">{{ statBadge(g.zone_label) }}</span>
              <span class="zone-chevron">{{ open[g.zone_label] ? '收起' : '展开' }}</span>
            </div>
          </div>

          <div class="card-grid" v-if="g.count > 0">
            <article v-for="b in visible(g.zone_label, g.boards)" :key="b.board_id"
                     class="cockpit-card" :class="ZONE_TONE[b.zone_label]"
                     @click="openBoard(b)">
              <header class="card-head">
                <div class="card-title">
                  <strong>{{ b.board_name }}</strong>
                  <span class="badge-style">{{ STYLE_LABEL[b.style] || b.style }}</span>
                  <span class="badge-lv">{{ b.level }}</span>
                </div>
                <span class="badge-pool" v-if="b.in_pool">W-buffer 持仓</span>
                <span class="badge-pool ghost" v-else-if="b.weeks_in_pool > 0">在池 {{ b.weeks_in_pool }} 周</span>
              </header>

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
                <template v-if="b.executable && b.etf_code">
                  <span class="etf-code">{{ b.etf_code }}</span>
                  <span class="etf-name">{{ b.etf_name }}</span>
                  <span class="etf-dev">对板指偏离 {{ pct1(b.board_deviation) }}</span>
                </template>
                <span v-else class="pill disabled">不可执行 · 无映射 ETF（按现金）</span>
              </div>

              <div class="say met"><span>已达标</span>{{ b.met_conditions }}</div>
              <div class="say miss"><span>差什么</span>{{ b.missing_conditions }}</div>
              <div class="say wait"><span>等什么</span>{{ b.wait_for_trigger }}</div>
            </article>
          </div>

          <div v-else class="empty-note">当前筛选下该区没有板块。</div>

          <div class="zone-foot" v-if="hiddenCount(g.zone_label, g.boards) > 0">
            <button class="btn ghost" @click="expand(g.zone_label)">
              展开其余 {{ hiddenCount(g.zone_label, g.boards) }} 个
            </button>
          </div>
        </div>

        <div class="panel hint">
          <h2>怎么读这一页</h2>
          <p>{{ data.cockpit_note }}</p>
          <p class="mono-note">{{ data.zone_rule_note }}</p>
          <p class="mono-note">{{ data.signal_note }}</p>
        </div>
      </template>
    </section>
  `,
});
