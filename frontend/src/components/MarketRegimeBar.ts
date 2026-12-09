/** 全市场宏观水温与滚动 20 日活体胜率看板（驾驶舱/产业链/个股总览 + 四类详情页历史回看通用）。 */
import { computed, defineComponent } from "vue";
import type { PropType } from "vue";
import type { MarketRegime } from "../api";

export default defineComponent({
  name: "MarketRegimeBar",
  props: {
    regime: { type: Object as PropType<MarketRegime>, required: true },
    compact: { type: Boolean, default: false },
    isHistorical: { type: Boolean, default: false },
  },
  setup(props) {
    function fmtPct(v: number | null | undefined, digits = 1): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return `${(v * 100).toFixed(digits)}%`;
    }
    function fmtSigned(v: number | null | undefined, digits = 1): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return `${v >= 0 ? "+" : ""}${v.toFixed(digits)}%`;
    }
    function fmtSignedRatio(v: number | null | undefined, digits = 1): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      const p = v * 100;
      return `${p >= 0 ? "+" : ""}${p.toFixed(digits)}%`;
    }
    const calloutCls = computed(() => {
      const t = props.regime.strategy_tone || "normal";
      if (t === "risk") return "danger";
      if (t === "edge") return "warn";
      return "";
    });
    const mktCls = computed(() => {
      const c = props.regime.mkt_regime_code;
      if (c === "BULL") return "up";
      if (c === "BEAR") return "down";
      return "";
    });
    const capPillCls = computed(() => `zone-${props.regime.capitulation_tone || "normal"}`);

    return { fmtPct, fmtSigned, fmtSignedRatio, calloutCls, mktCls, capPillCls };
  },
  template: `
    <div :class="compact ? '' : 'panel'" :style="compact ? 'margin-top:10px;padding-top:10px;border-top:1px dashed var(--border);' : ''">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <strong v-if="compact" style="font-size:13px;">
            当日全市场宏观水温 &amp; 滚动20日活体胜率
          </strong>
          <h2 v-else style="margin:0;">
            全市场宏观水温与滚动 20 日活体胜率
          </h2>
          <span class="tag" :class="isHistorical ? 'tag-shadow' : 'tag-is'">
            {{ isHistorical ? '历史当天：' + regime.trade_date : '最新：' + regime.trade_date }}
          </span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <span class="zone-pill" :class="capPillCls">{{ regime.capitulation_grade }}</span>
          <span class="tag">{{ regime.style_regime_label }}</span>
        </div>
      </div>

      <div class="kpi-row" style="margin:0 0 8px;">
        <div class="kpi">
          <span class="kpi-label">牛熊周期（沪深300/MA60）</span>
          <strong :class="mktCls">{{ regime.mkt_regime_label }}</strong>
        </div>
        <div class="kpi">
          <span class="kpi-label">全市场成交额水位（250日）</span>
          <strong>{{ fmtPct(regime.amt_pct250, 1) }} · {{ regime.vol_regime_label }}</strong>
        </div>
        <div class="kpi">
          <span class="kpi-label">全A中位数PB水位（3年）</span>
          <strong :class="(regime.pb_pct750 ?? 1) <= 0.25 ? 'up' : ''">{{ fmtPct(regime.pb_pct750, 1) }} · {{ regime.pb_regime_label }}</strong>
        </div>
        <div class="kpi">
          <span class="kpi-label">20日两融余额增速</span>
          <strong :class="(regime.rzye_chg20_pct ?? 0) < -2 ? 'up' : (regime.rzye_chg20_pct ?? 0) > 2 ? 'down' : ''">
            {{ fmtSigned(regime.rzye_chg20_pct, 1) }} · {{ regime.margin_regime_label }}
          </strong>
        </div>
        <div class="kpi">
          <span class="kpi-label">全市场恐慌 / 急涨过热占比</span>
          <strong>
            <span :class="regime.panic_ratio >= 0.65 ? 'up' : ''">{{ fmtPct(regime.panic_ratio, 1) }}</span>
            /
            <span :class="regime.overheat_ratio >= 0.30 ? 'down' : ''">{{ fmtPct(regime.overheat_ratio, 1) }}</span>
          </strong>
        </div>
      </div>

      <div class="muted" style="font-size:12px;margin-bottom:8px;line-height:1.6;">
        <strong>滚动 20 日活体 T+5 实盘胜率</strong>（严格滞后 T-5 无未来函数）：
        右侧温和 <strong>{{ fmtPct(regime.roll20_right_win5, 1) }}</strong>（中位 {{ fmtSignedRatio(regime.roll20_right_med5, 1) }} · {{ regime.meta_right_label }}，n={{ regime.roll20_right_n }}） ·
        左侧试错 <strong>{{ fmtPct(regime.roll20_left_win5, 1) }}</strong>（n={{ regime.roll20_left_n }}） ·
        冰点抄底 <strong>{{ fmtPct(regime.roll20_cap_win5, 1) }}</strong>（n={{ regime.roll20_cap_n }}） ·
        急涨追高 <strong>{{ fmtPct(regime.roll20_overheat_win5, 1) }}</strong>（{{ regime.meta_overheat_label }}，n={{ regime.roll20_overheat_n }}）
      </div>

      <div class="callout" :class="calloutCls" style="margin:0;padding:8px 12px;font-size:12.5px;">
        <strong>当前宏观策略提示：</strong>{{ regime.strategy_hint }}
      </div>
    </div>
  `,
});
