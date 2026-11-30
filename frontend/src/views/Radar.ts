/** 模块 1：板块雷达首页。 */
import { computed, defineComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, isAbortError } from "../api";
import type { BoardRow, Radar } from "../api";
import { navigate } from "../lib/router";
import { pct, score, zoneTone } from "../lib/format";

export default defineComponent({
  name: "RadarView",
  setup() {
    const data = ref<Radar | null>(null);
    const error = ref("");
    const caliber = ref("csi_exact");
    const level = ref("L1");
    let ac: AbortController | null = null;

    async function load() {
      if (ac) ac.abort();
      ac = new AbortController();
      error.value = "";
      try {
        data.value = await api.radar(
          { caliber: caliber.value || undefined, level: level.value || undefined },
          ac.signal,
        );
      } catch (e) {
        if (isAbortError(e)) return;
        error.value = (e as Error).message;
      }
    }
    onMounted(load);
    onBeforeUnmount(() => ac?.abort());
    watch([caliber, level], load);

    const zones = computed(() => {
      const d = data.value;
      if (!d) return [] as { key: string; title: string; note: string; rows: BoardRow[] }[];
      return [
        { key: "entry", title: "Top2 进场区", note: "排名前 2（大池按前 20% 缩放）且未持仓：W-buffer 进场观察区", rows: d.zones.entry },
        { key: "hold", title: "持仓区", note: "上期在池且排名仍在安全带内：趋势未坏，继续持有", rows: d.zones.hold },
        { key: "exit", title: "Top5 出场区", note: "上期在池但已跌出安全带：按规则卖出", rows: d.zones.exit },
      ];
    });

    function openBoard(row: BoardRow) {
      navigate("board", row.board_id);
    }

    return { data, error, caliber, level, zones, load, openBoard, pct, score, zoneTone };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>板块雷达</h1>
          <p class="sub">
            唯一节奏：W-buffer（周频跟踪 + Top2 进 / Top5 出）· 预注册规则，不调参
          </p>
        </div>
        <div class="head-meta" v-if="data">
          <span>调仓日 {{ data.pool.rebalance_date || '—' }}</span>
          <span>下次 {{ data.pool.next_date || '—' }}</span>
          <span>换手 {{ pct(data.pool.turnover) }}</span>
          <span class="tag" :class="data.oos_label ? 'tag-burn' : 'tag-is'">
            {{ data.oos_label || 'IS 段' }}
          </span>
        </div>
      </header>

      <div class="filters">
        <label>口径
          <select v-model="caliber">
            <option value="csi_exact">中证精确（W-buffer 主池）</option>
            <option value="sw_upper_bound">申万上界</option>
            <option value="">全部口径</option>
          </select>
        </label>
        <label>层级
          <select v-model="level">
            <option value="L1">L1 一级</option>
            <option value="L2">L2 二级</option>
            <option value="">全部层级</option>
          </select>
        </label>
        <button class="btn ghost" type="button" @click="load">刷新</button>
      </div>

      <div v-if="error" class="panel danger">加载失败：{{ error }} <button class="btn" @click="load">重试</button></div>

      <template v-if="data">
        <div class="kpi-row">
          <div class="kpi"><span class="kpi-label">进场区</span><strong>{{ data.counts.entry }}</strong></div>
          <div class="kpi"><span class="kpi-label">持仓区</span><strong>{{ data.counts.hold }}</strong></div>
          <div class="kpi"><span class="kpi-label">出场区</span><strong>{{ data.counts.exit }}</strong></div>
          <div class="kpi"><span class="kpi-label">观望</span><strong>{{ data.counts.watch }}</strong></div>
          <div class="kpi"><span class="kpi-label">可执行 ETF 覆盖</span>
            <strong>{{ data.executable_boards }}/{{ data.total_boards }}</strong>
          </div>
          <div class="kpi warn"><span class="kpi-label">平均现金空位</span>
            <strong>{{ pct(data.cash_slot_share_avg, 0) }}</strong>
          </div>
        </div>

        <div class="zone-grid">
          <div v-for="z in zones" :key="z.key" class="panel zone" :class="'zone-' + z.key">
            <div class="zone-head">
              <h2>{{ z.title }}</h2>
              <span class="count">{{ z.rows.length }}</span>
            </div>
            <p class="zone-note">{{ z.note }}</p>
            <div v-if="!z.rows.length" class="muted">本期无板块</div>
            <ul class="board-list">
              <li v-for="b in z.rows" :key="b.board_id" @click="openBoard(b)">
                <div class="bl-main">
                  <span class="bl-name">{{ b.board_name }}</span>
                  <span class="bl-tag">{{ b.caliber === 'csi_exact' ? '中证' : '申万' }} · {{ b.level }}</span>
                </div>
                <div class="bl-metrics">
                  <span class="pill">#{{ b.pool_rank }} / {{ b.pool_size }}</span>
                  <span class="pill">强度 {{ score(b.strength_pct) }}</span>
                  <span class="pill">在池 {{ b.weeks_in_pool }} 周</span>
                  <span v-if="b.executable" class="pill ok">{{ b.etf_code }}</span>
                  <span v-else class="pill disabled" :title="'现金空位 ' + pct(b.cash_slot_share, 0)">
                    不可执行 · 现金 {{ pct(b.cash_slot_share, 0) }}
                  </span>
                </div>
              </li>
            </ul>
          </div>
        </div>

        <div class="panel">
          <h2>观望区（未进 Top2，且不在池）</h2>
          <p class="zone-note">仅作对照：这些板块排名不在进场区，按规则不产生任何动作。</p>
          <div class="watch-grid">
            <span v-for="b in data.watch.slice(0, 24)" :key="b.board_id" class="watch-item"
                  @click="openBoard(b)">
              {{ b.board_name }}
              <small class="bl-tag">{{ b.caliber === 'csi_exact' ? '中证' : '申万' }} {{ b.level }}</small>
              <i :class="zoneTone(b.zone_status)">{{ b.pool_rank ? '#' + b.pool_rank : '–' }}</i>
            </span>
          </div>
        </div>

        <div class="panel note-panel">
          <p>{{ data.signal_note }}</p>
          <p class="muted">{{ data.disclaimer }}</p>
        </div>
      </template>
    </section>
  `,
});
