/** 全市场宏观水温与滚动 20 日活体胜率看板（驾驶舱完整展开；产业链/个股支持单行精简模式）。 */
import { computed, defineComponent } from "vue";
import type { PropType } from "vue";
import type { MarketRegime } from "../api";
import { isReplayMode } from "../lib/replay";

export default defineComponent({
  name: "MarketRegimeBar",
  props: {
    regime: { type: Object as PropType<MarketRegime>, required: true },
    compact: { type: Boolean, default: false },
    slim: { type: Boolean, default: false },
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
    // 语义色与涨跌色解耦：熊市用琥珀警示色、牛市用青蓝/正色、去杠杆利于出清用青蓝
    const mktStyle = computed(() => {
      const c = props.regime.mkt_regime_code;
      if (c === "BULL") return { color: "#15803d" };
      if (c === "BEAR") return { color: "#b45309" };
      return { color: "#0369a1" };
    });
    const mrgStyle = computed(() => {
      const v = props.regime.rzye_chg20_pct ?? 0;
      if (v < -2) return { color: "#0369a1" };
      if (v > 2) return { color: "#b45309" };
      return {};
    });
    const capPillCls = computed(() => `zone-${props.regime.capitulation_tone || "normal"}`);

    return { fmtPct, fmtSigned, fmtSignedRatio, calloutCls, mktStyle, mrgStyle, capPillCls, isReplayMode };
  },
  template: `
    <div v-if="slim"
         class="panel"
         style="padding:9px 14px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:12px;">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>宏观水温</strong>
        <span class="tag" :class="isReplayMode ? 'tag-shadow' : 'tag-is'">{{ regime.trade_date }}</span>
        <strong :style="mktStyle">{{ regime.mkt_regime_label }}</strong>
        <span class="muted">·</span>
        <span>成交额 <strong>{{ fmtPct(regime.amt_pct250, 1) }}</strong>（{{ regime.vol_regime_label }}）</span>
        <span class="muted">·</span>
        <span>全A PB <strong>{{ fmtPct(regime.pb_pct750, 1) }}</strong></span>
        <span class="muted">·</span>
        <span>两融 <strong :style="mrgStyle">{{ fmtSigned(regime.rzye_chg20_pct, 1) }}</strong></span>
        <span class="muted">·</span>
        <span>恐慌/过热 <strong>{{ fmtPct(regime.panic_ratio, 1) }} / {{ fmtPct(regime.overheat_ratio, 1) }}</strong></span>
        <span class="muted">·</span>
        <span>20日右侧胜率 <strong>{{ fmtPct(regime.roll20_right_win5, 1) }}</strong></span>
      </div>
      <span class="zone-pill" :class="capPillCls">{{ regime.capitulation_grade }}</span>
    </div>

    <div v-else :class="compact ? '' : 'panel'" :style="compact ? 'margin-top:10px;padding-top:10px;border-top:1px dashed var(--border);' : 'padding:12px 16px;'">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <strong v-if="compact" style="font-size:13px;">
            当日全市场宏观水温 &amp; 滚动20日活体胜率
          </strong>
          <h2 v-else style="margin:0;font-size:15px;">
            全市场宏观水温与滚动 20 日活体胜率
          </h2>
          <span class="tag" :class="(isHistorical || isReplayMode) ? 'tag-shadow' : 'tag-is'">
            {{ (isHistorical || isReplayMode) ? '历史锚点：' + regime.trade_date : '最新：' + regime.trade_date }}
          </span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <span class="zone-pill" :class="capPillCls">{{ regime.capitulation_grade }}</span>
          <span class="tag">{{ regime.style_regime_label }}</span>
        </div>
      </div>

      <div class="kpi-row" style="margin:0 0 6px;">
        <div class="kpi" style="padding:8px 10px;">
          <span class="kpi-label">牛熊周期（沪深300/MA60）</span>
          <strong :style="mktStyle">{{ regime.mkt_regime_label }}</strong>
        </div>
        <div class="kpi" style="padding:8px 10px;">
          <span class="kpi-label">全市场成交额水位（250日）</span>
          <strong>{{ fmtPct(regime.amt_pct250, 1) }} · {{ regime.vol_regime_label }}</strong>
        </div>
        <div class="kpi" style="padding:8px 10px;">
          <span class="kpi-label">全A中位数PB水位（3年）</span>
          <strong :style="(regime.pb_pct750 ?? 1) <= 0.25 ? { color: '#15803d' } : {}">{{ fmtPct(regime.pb_pct750, 1) }} · {{ regime.pb_regime_label }}</strong>
        </div>
        <div class="kpi" style="padding:8px 10px;">
          <span class="kpi-label">20日两融余额增速</span>
          <strong :style="mrgStyle">{{ fmtSigned(regime.rzye_chg20_pct, 1) }} · {{ regime.margin_regime_label }}</strong>
        </div>
        <div class="kpi" style="padding:8px 10px;">
          <span class="kpi-label">全市场恐慌 / 急涨过热占比</span>
          <strong>
            <span :style="regime.panic_ratio >= 0.65 ? { color: '#15803d' } : {}">{{ fmtPct(regime.panic_ratio, 1) }}</span>
            /
            <span :style="regime.overheat_ratio >= 0.30 ? { color: '#c0392b' } : {}">{{ fmtPct(regime.overheat_ratio, 1) }}</span>
          </strong>
        </div>
      </div>

      <div class="muted" style="font-size:12px;margin-bottom:6px;line-height:1.5;">
        <strong>滚动 20 日活体 T+5 实盘胜率</strong>（滞后 T-5 无未来函数）：
        右侧温和 <strong>{{ fmtPct(regime.roll20_right_win5, 1) }}</strong>（中位 {{ fmtSignedRatio(regime.roll20_right_med5, 1) }} · {{ regime.meta_right_label }}，n={{ regime.roll20_right_n }}） ·
        左侧试错 <strong>{{ fmtPct(regime.roll20_left_win5, 1) }}</strong>（n={{ regime.roll20_left_n }}） ·
        冰点抄底 <strong>{{ fmtPct(regime.roll20_cap_win5, 1) }}</strong>（n={{ regime.roll20_cap_n }}） ·
        急涨追高 <strong>{{ fmtPct(regime.roll20_overheat_win5, 1) }}</strong>（{{ regime.meta_overheat_label }}，n={{ regime.roll20_overheat_n }}）
      </div>

      <div class="callout" :class="calloutCls" style="margin:0;padding:7px 12px;font-size:12.5px;">
        <strong>当前宏观策略提示：</strong>{{ regime.strategy_hint }}
      </div>
    </div>
  `,
});
