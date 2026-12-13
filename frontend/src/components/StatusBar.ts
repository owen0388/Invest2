/** 顶部常驻状态条：数据新鲜度 / 市场状态 / 双口径差值 / 免责横幅。 */
import { computed, defineComponent } from "vue";
import type { PropType } from "vue";
import type { MetaStatus } from "../api";
import { pp, pct } from "../lib/format";
import { isReplayMode, replayDate } from "../lib/replay";

export default defineComponent({
  name: "StatusBar",
  props: {
    status: { type: Object as PropType<MetaStatus | null>, default: null },
    error: { type: String, default: "" },
  },
  setup(props) {
    const stale = computed(() => Boolean(props.status?.stale));
    const market = computed(() => {
      const s = props.status?.market_state?.state;
      if (s === "trend_bull") return { text: "趋势向上（trend_bull）", cls: "up" };
      if (s === "trend_bear") return { text: "趋势向下（trend_bear）", cls: "down" };
      return { text: "未知", cls: "" };
    });
    const caliber = computed(() => props.status?.caliber_diff ?? {});
    const caliberAlert = computed(() => Boolean(caliber.value.alert));
    const staleTables = computed(() => (props.status?.tables ?? []).filter((t) => t.stale));
    const sampleLabel = computed(() => {
      const s = props.status;
      if (!s) return "—";
      if (s.oos_label !== undefined) return s.oos_label || "IS 段";
      if (s.anchor_date && s.anchor_date >= s.labels.burned_oos_window[0]) {
        return s.labels.burned_oos;
      }
      return "IS 段";
    });
    const sampleClass = computed(() => {
      const lbl = sampleLabel.value;
      if (lbl.includes("BURNED")) return "warn";
      if (lbl.includes("LIVE") || lbl.includes("前瞻")) return "ok";
      return "";
    });
    return { stale, market, caliber, caliberAlert, staleTables, sampleLabel, sampleClass, pp, pct, isReplayMode, replayDate };
  },
  template: `
    <div class="statusbar">
      <div v-if="error" class="status-chip danger">接口异常：{{ error }}</div>
      <template v-else-if="!status">
        <div class="status-chip">加载中…</div>
      </template>
      <template v-else>
        <div class="status-chip" :class="isReplayMode ? 'warn' : (stale ? 'danger' : 'ok')">
          <strong>{{ isReplayMode ? '回放锚点' : '数据锚点' }}</strong> {{ isReplayMode ? replayDate : (status.anchor_date || '—') }}
          <span v-if="!isReplayMode && stale">· 已过期</span>
        </div>
        <div class="status-chip" :class="market.cls"><strong>市场状态</strong> {{ market.text }}</div>
        <div class="status-chip" :class="caliberAlert ? 'warn' : ''">
          <strong>双口径差值</strong>
          {{ caliber.diff_pp === undefined ? '—' : pp(caliber.diff_pp / 100) }}
          <span v-if="caliber.alert">· 告警</span>
        </div>
        <div class="status-chip" :class="isReplayMode ? 'warn' : sampleClass">
          <strong>样本标签</strong>
          {{ isReplayMode ? '历史回放' : sampleLabel }}
        </div>
      </template>
    </div>
    <div v-if="stale && staleTables.length" class="alert-banner">
      数据过期告警：
      <span v-for="t in staleTables" :key="t.name" class="alert-item">
        {{ t.name }}（{{ t.last_date || '无数据' }}{{ t.age_days !== null ? '，' + t.age_days + ' 天前' : '' }}）
      </span>
    </div>
  `,
});
