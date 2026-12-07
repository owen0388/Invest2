/** 模块 0（首页）：每日机会与风险驾驶舱。透明 5+4 规则，非黑盒评分。 */
import { computed, defineComponent, onMounted, ref } from "vue";
import { api } from "../api";
import type { Cockpit, CockpitBoard, CockpitStats, RhythmRadarItem, ZoneStat } from "../api";
import { navigate } from "../lib/router";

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
    function openBoardId(id: string) {
      navigate("board", id);
    }
    function openNode(chainId: string, nodeId: string) {
      navigate("node", `${chainId}:${nodeId}`);
    }
    function openCompany(code: string) {
      navigate("company", code);
    }

    function pct1(v: number | null | undefined): string {
      if (v === null || v === undefined || Number.isNaN(v)) return "–";
      return `${(v * 100).toFixed(1)}%`;
    }

    const chips = computed(() => {
      const c = data.value?.counts || {};
      const rr = data.value?.rhythm_radar;
      const capN = (rr?.capitulation_boards?.length ?? 0) + (rr?.capitulation_nodes?.length ?? 0) + (rr?.golden_stocks?.length ?? 0);
      const leftN = (rr?.left_trial_boards?.length ?? 0) + (rr?.left_trial_nodes?.length ?? 0) + (rr?.left_trial_stocks?.length ?? 0);
      const ovhN = (rr?.overheat_boards?.length ?? 0) + (rr?.overheat_nodes?.length ?? 0);
      return [
        { key: "黄金极限抄底", label: "冰点抄底", n: capN },
        { key: "左侧止跌试错", label: "左侧试错", n: leftN },
        { key: "急涨乖离禁追", label: "急涨禁追", n: ovhN },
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

    interface RhythmCard {
      uid: string;
      kind: "board" | "node" | "stock";
      kindLabel: string;
      title: string;
      subTag: string;
      isGolden: boolean;
      rhythmLabel: string;
      quintile: number;
      riskGate: string;
      compositeScore: number;
      valuationOdds: number;
      win60: number | null;
      p10: number | null;
      rr60: number | null;
      actionHint: string;
      targetId: string;
    }

    function toCards(
      boards: RhythmRadarItem[],
      nodes: RhythmRadarItem[],
      stocks: RhythmRadarItem[],
      hint: string,
    ): RhythmCard[] {
      const out: RhythmCard[] = [];
      for (const b of boards) {
        out.push({
          uid: "b:" + b.board_id,
          kind: "board",
          kindLabel: STYLE_LABEL[b.style || ""] || "板块",
          title: b.board_name || b.board_id || "",
          subTag: b.level || "",
          isGolden: b.rhythm_code === "GOLDEN_CAPITULATION",
          rhythmLabel: b.rhythm_label,
          quintile: b.quintile,
          riskGate: b.risk_gate || "CAUTION",
          compositeScore: Number(b.composite_score ?? 0),
          valuationOdds: Number(b.valuation_odds ?? 0),
          win60: b.win_rate_60d ?? null,
          p10: b.p10_tail_60d ?? null,
          rr60: b.empirical_rr_60d ?? null,
          actionHint: b.rhythm_code === "GOLDEN_CAPITULATION"
            ? "极端恐慌 + 主力资金逆势吸筹（7年20日胜率 86.6%），高赔率黄金抄底区，建议分批建仓。"
            : hint,
          targetId: String(b.board_id || ""),
        });
      }
      for (const n of nodes) {
        out.push({
          uid: "n:" + n.chain_id + ":" + n.node_id,
          kind: "node",
          kindLabel: "产业链环节",
          title: n.node_name || n.node_id || "",
          subTag: n.chain_name || "",
          isGolden: n.rhythm_code === "GOLDEN_CAPITULATION",
          rhythmLabel: n.rhythm_label,
          quintile: n.quintile,
          riskGate: n.risk_gate || "CAUTION",
          compositeScore: Number(n.composite_score ?? 0),
          valuationOdds: Number(n.valuation_odds ?? 0),
          win60: n.win_rate_60d ?? null,
          p10: n.p10_tail_60d ?? null,
          rr60: n.empirical_rr_60d ?? null,
          actionHint: n.rhythm_code === "GOLDEN_CAPITULATION"
            ? "产业链细分环节极端冰点 + 资金逆势净流入（7年20日胜率 78.9%），可精选龙头分批试错。"
            : hint,
          targetId: `${n.chain_id}:${n.node_id}`,
        });
      }
      for (const s of stocks) {
        out.push({
          uid: "s:" + s.ts_code,
          kind: "stock",
          kindLabel: s.rhythm_code === "GOLDEN_CAPITULATION" ? "★黄金冰点个股" : "左侧试错个股",
          title: s.name || s.ts_code || "",
          subTag: s.ts_code || "",
          isGolden: s.rhythm_code === "GOLDEN_CAPITULATION",
          rhythmLabel: s.rhythm_label,
          quintile: s.quintile,
          riskGate: s.risk_gate || "CAUTION",
          compositeScore: Number(s.composite_score ?? 0),
          valuationOdds: Number(s.valuation_odds ?? 0),
          win60: s.win_rate_60d ?? null,
          p10: s.p10_tail_60d ?? null,
          rr60: s.empirical_rr_60d ?? null,
          actionHint: s.rhythm_code === "GOLDEN_CAPITULATION"
            ? "盈利个股极端超跌 + 近5日资金逆势净流入（7年20日胜率 70.2%/均收 +10%），适合分批左侧试错。"
            : hint,
          targetId: String(s.ts_code || ""),
        });
      }
      return out;
    }

    const rhythmZones = computed(() => {
      const rr = data.value?.rhythm_radar;
      if (!rr) return [] as { key: string; title: string; sub: string; tone: string; badge: string; cards: RhythmCard[] }[];
      return [
        {
          key: "黄金极限抄底",
          title: "黄金 / 极限冰点抄底区",
          sub: "空间跌透 + 极度冰点（主力资金逆势净流入标为 ★黄金冰点，7年20日胜率 86.6%）",
          tone: "zone-left",
          badge: "7年实证：板块20日胜率 75%~87% / 个股 65%~70%",
          cards: toCards(
            rr.capitulation_boards || [],
            rr.capitulation_nodes || [],
            rr.golden_stocks || [],
            "空间跌透 + 极度冰点，可先打 1/3 底仓试错；若主力资金转正将升级为 ★黄金冰点。",
          ),
        },
        {
          key: "左侧止跌试错",
          title: "左侧止跌试错区",
          sub: "低估缩量 + 初现止跌拐头且未急涨（7年实证5日暴跌踩雷率仅 5.6%）",
          tone: "zone-trend",
          badge: "7年实证：5日踩雷率 5.6% / 60日盈亏比 2.42:1",
          cards: toCards(
            rr.left_trial_boards || [],
            rr.left_trial_nodes || [],
            rr.left_trial_stocks || [],
            "低估值缩量 + 初现止跌拐头，适合小仓位左侧试错，跌破前低严格止损。",
          ),
        },
        {
          key: "急涨乖离禁追",
          title: "急涨乖离 · 禁追反弹预警区",
          sub: "5日急涨 ≥8% 或偏离 MA20 ≥6%（7年实证5日大跌踩雷率 15.8%，翻倍风险）",
          tone: "zone-risk",
          badge: "7年实证：5日暴跌踩雷率 15.8% / 60日盈亏比 0.68:1",
          cards: toCards(
            rr.overheat_boards || [],
            rr.overheat_nodes || [],
            [],
            "短期急涨偏离 MA20 过大，严禁追阳线；已有持仓可逢高分批降成本，空仓等回踩 MA20。",
          ),
        },
      ];
    });

    function openRhythmCard(c: RhythmCard) {
      if (c.kind === "board") navigate("board", c.targetId);
      else if (c.kind === "node") navigate("node", c.targetId);
      else navigate("company", c.targetId);
    }

    function visibleCards(key: string, cards: RhythmCard[]): RhythmCard[] {
      if (showAll.value[key] || open.value[key]) return cards;
      return cards.slice(0, 8);
    }
    function hiddenCards(key: string, cards: RhythmCard[]): number {
      if (showAll.value[key] || open.value[key]) return 0;
      return Math.max(0, cards.length - 8);
    }

    return {
      data, stats, error, caliber, level, style, execOnly,
      load, statBadge, toggle, expand, visible, hiddenCount, openBoard, openBoardId, openNode, openCompany, jumpZone,
      rhythmZones, openRhythmCard, visibleCards, hiddenCards,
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

        <div v-for="rz in rhythmZones" :key="rz.key" :id="'zone-' + rz.key" class="zone-block">
          <div class="zone-head" :class="rz.tone" @click="toggle(rz.key)">
            <div class="zone-title">
              <span class="zone-dot"></span>
              <strong>{{ rz.title }}</strong>
              <span class="zone-sub">{{ rz.sub }}</span>
            </div>
            <div class="zone-right-side">
              <span class="zone-count">{{ rz.cards.length }}</span>
              <span class="zone-badge">{{ rz.badge }}</span>
              <span class="zone-chevron">{{ open[rz.key] ? '收起' : '展开' }}</span>
            </div>
          </div>

          <div class="card-grid" v-if="rz.cards.length > 0">
            <article v-for="c in visibleCards(rz.key, rz.cards)" :key="c.uid"
                     class="cockpit-card" :class="rz.tone" @click="openRhythmCard(c)">
              <header class="card-head">
                <div class="card-title">
                  <strong>{{ c.title }}</strong>
                  <span class="badge-style">{{ c.kindLabel }}</span>
                  <span v-if="c.subTag" class="badge-lv">{{ c.subTag }}</span>
                  <span class="pill" :class="c.isGolden ? 'ok' : rz.tone === 'zone-risk' ? 'warn-cell' : ''">
                    {{ c.isGolden ? '★ 黄金冰点' : c.rhythmLabel }}
                  </span>
                </div>
                <span class="badge-pool" :class="c.riskGate === 'VETO' ? '' : 'ghost'">
                  Q{{ c.quintile }} · {{ c.riskGate === 'PASS' ? '放行' : c.riskGate === 'VETO' ? '红牌' : '警示' }}
                </span>
              </header>

              <div class="bar-row">
                <span class="bar-label">实证综合</span>
                <div class="bar"><div class="bar-fill opp" :style="{ width: Math.min(100, c.compositeScore) + '%' }"></div></div>
                <span class="bar-val">{{ c.compositeScore.toFixed(0) }}分</span>
              </div>
              <div class="bar-row">
                <span class="bar-label">估值赔率</span>
                <div class="bar"><div class="bar-fill" :class="rz.tone === 'zone-risk' ? 'risk' : 'opp'" :style="{ width: Math.min(100, c.valuationOdds) + '%' }"></div></div>
                <span class="bar-val">{{ c.valuationOdds.toFixed(0) }}分</span>
              </div>

              <p class="say met">
                <span>7年实证</span>
                60日胜率 {{ pct1(c.win60) }} · 盈亏比 {{ c.rr60 ? c.rr60.toFixed(2) + ':1' : '–' }} · 尾部10% {{ pct1(c.p10) }}
              </p>
              <p class="say wait"><span>操作提示</span>{{ c.actionHint }}</p>
            </article>
          </div>
          <div v-else class="empty-note">当前交易日无标的落入该区。</div>

          <button v-if="hiddenCards(rz.key, rz.cards) > 0" type="button" class="btn-more"
                  @click="expand(rz.key)">
            展开其余 {{ hiddenCards(rz.key, rz.cards) }} 个标的
          </button>
          <button v-else-if="showAll[rz.key] && rz.cards.length > 8" type="button" class="btn-more"
                  @click="expand(rz.key)">
            收起至前 8 个
          </button>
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
                  <span v-if="b.rhythm_label" class="pill"
                        :class="b.rhythm_code === 'SHORT_OVERHEAT' ? 'warn-cell'
                          : (b.rhythm_code === 'GOLDEN_CAPITULATION' || b.rhythm_code === 'CAPITULATION' || b.rhythm_code === 'LEFT_TRIAL') ? 'ok' : ''">
                    {{ b.rhythm_label }}
                  </span>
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
