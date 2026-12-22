/** 7 年实证 4 维连续分位 + 独立风险闸门 + 历史条件赔率卡片（板块/个股通用）。 */
import { computed, defineComponent } from "vue";
import type { PropType } from "vue";
import type { EmpiricalCardData } from "../api";
import { isReplayMode } from "../lib/replay";

const GATE_META: Record<string, { label: string; cls: string }> = {
  PASS: { label: "风险闸门：放行 (PASS)", cls: "zone-left" },
  CAUTION: { label: "风险闸门：警示 (CAUTION)", cls: "zone-edge" },
  VETO: { label: "风险闸门：红牌否决 (VETO)", cls: "zone-risk" },
};

const DIM_LABELS_BOARD: [keyof EmpiricalCardData, string, string][] = [
  ["valuation_odds", "估值与赔率", "valuation_odds"],
  ["fundamental_accel", "景气加速度", "fundamental_accel"],
  ["trend_structure", "低拥挤筹码结构", "trend_structure"],
  ["flow_resonance", "资金与非拥挤共振", "flow_resonance"],
];

const DIM_LABELS_STOCK: [keyof EmpiricalCardData, string, string][] = [
  ["valuation_odds", "估值与赔率", "valuation_odds"],
  ["fundamental_accel", "景气加速度", "fundamental_accel"],
  ["trend_structure", "防追高与低波筹码", "trend_structure"],
  ["chain_resonance", "产业链环节共振", "chain_resonance"],
];

const DIM_LABELS_CHAIN: [keyof EmpiricalCardData, string, string][] = [
  ["valuation_odds", "估值与赔率", "valuation_odds"],
  ["fundamental_accel", "景气加速度", "fundamental_accel"],
  ["trend_structure", "趋势与低拥挤结构", "trend_structure"],
  ["chain_resonance", "中期强度与共振", "chain_resonance"],
];

export default defineComponent({
  name: "EmpiricalCard",
  props: {
    empirical: { type: Object as PropType<EmpiricalCardData>, required: true },
    mode: { type: String as PropType<"board" | "stock" | "chain">, required: true },
    activeDate: { type: String, default: "" },
    isHistorical: { type: Boolean, default: false },
  },
  emits: ["reset-date"],
  setup(props, { emit }) {
    const gateInfo = computed(() => GATE_META[props.empirical.risk_gate] || GATE_META.CAUTION);
    const dims = computed(() => {
      const spec =
        props.mode === "board"
          ? DIM_LABELS_BOARD
          : props.mode === "chain"
            ? DIM_LABELS_CHAIN
            : DIM_LABELS_STOCK;
      const w = props.empirical.weights || {};
      return spec.map(([key, label, wKey]) => {
        const val = props.empirical[key] as number | null | undefined;
        const wt = w[wKey];
        return {
          key: wKey,
          label,
          val: val === null || val === undefined || !Number.isFinite(val) ? null : val,
          weightPct: wt !== undefined ? `${(wt * 100).toFixed(1)}%` : "–",
        };
      });
    });

    function fmtPct(v: number | null | undefined, digits = 1): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      return `${(v * 100).toFixed(digits)}%`;
    }
    function fmtSignedPct(v: number | null | undefined, digits = 2): string {
      if (v === null || v === undefined || !Number.isFinite(v)) return "–";
      const p = v * 100;
      return `${p >= 0 ? "+" : ""}${p.toFixed(digits)}%`;
    }
    function qCls(q: number): string {
      if (q >= 5) return "zone-right";
      if (q === 4) return "zone-left";
      if (q === 3) return "zone-trend";
      if (q === 2) return "zone-edge";
      return "zone-risk";
    }

    return { gateInfo, dims, fmtPct, fmtSignedPct, qCls, emit, isReplayMode };
  },
  template: `
    <div class="panel">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
        <h2 style="margin:0;">
          7 年实证 4 维分位 · 历史条件风险收益比
          <small class="muted" v-if="empirical.date_range && empirical.date_range.length === 2">
            （样本 {{ empirical.date_range[0] }} ~ {{ empirical.date_range[1] }}）
          </small>
        </h2>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span v-if="activeDate" class="tag" :class="(isHistorical || isReplayMode) ? 'tag-shadow' : 'tag-is'">
            {{ isHistorical ? '历史回看：' + activeDate : isReplayMode ? '回放锚点：' + activeDate : '当前最新：' + activeDate }}
          </span>
          <button v-if="isHistorical" type="button" class="btn ghost" style="padding:3px 9px;font-size:11.5px;"
                  @click="emit('reset-date')">回到最新日</button>
          <span class="zone-pill" :class="qCls(empirical.quintile)">
            {{ empirical.quintile_label }} · 综合 {{ empirical.composite_score?.toFixed(1) ?? '–' }}
          </span>
          <span class="zone-pill" :class="gateInfo.cls">{{ gateInfo.label }}</span>
        </div>
      </div>

      <p class="hint-line">
        权重由 2019 年至今非重叠样本外 IC/IR 收缩生成（非主观拍脑袋）；风险闸门独立判定、不参与加权抵消。
        <span v-if="activeDate && !isHistorical">点击下方走势图任意日期可回看当天实证分位与赔率。</span>
      </p>

      <div v-if="empirical.rhythm_label" class="callout"
           :class="empirical.rhythm_tone === 'risk' ? 'danger' : empirical.rhythm_tone === 'edge' ? 'warn' : ''"
           style="margin:8px 0 10px;padding:9px 12px;display:flex;flex-direction:column;gap:4px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="zone-pill" :class="'zone-' + (empirical.rhythm_tone || 'normal')">
            节奏：{{ empirical.rhythm_label }}
          </span>
          <span style="font-size:12.5px;">{{ empirical.rhythm_hint }}</span>
        </div>
        <div v-if="empirical.rhythm_stats && empirical.rhythm_stats.sample_count" class="muted" style="font-size:12px;">
          该节奏 7 年实证（{{ empirical.rhythm_stats.sample_count }} 次）：
          5日胜率 {{ fmtPct(empirical.rhythm_stats.win_rate_5d) }} ·
          5日大跌踩雷率 {{ fmtPct(empirical.rhythm_stats.crash_rate_5d) }} ·
          20日胜率 {{ fmtPct(empirical.rhythm_stats.win_rate_20d) }}（中位 {{ fmtSignedPct(empirical.rhythm_stats.median_ret_20d, 1) }}） ·
          60日胜率 {{ fmtPct(empirical.rhythm_stats.win_rate_60d) }}（中位 {{ fmtSignedPct(empirical.rhythm_stats.median_ret_60d, 1) }}，盈亏比 {{ empirical.rhythm_stats.rr_60d ? empirical.rhythm_stats.rr_60d.toFixed(2) + ':1' : '–' }}）
        </div>
      </div>

      <div v-if="empirical.strategy_signals && empirical.strategy_signals.length"
           style="margin:8px 0 10px;display:flex;flex-direction:column;gap:8px;">
        <div v-for="sig in empirical.strategy_signals" :key="sig.code"
             class="callout"
             :class="sig.tone === 'risk' ? 'danger' : sig.tone === 'edge' ? 'warn' : ''"
             style="margin:0;padding:10px 12px;display:flex;flex-direction:column;gap:6px;"
             :style="{
               borderLeft: '4px solid ' + (sig.tone === 'risk' ? '#dc2626' : sig.tone === 'edge' ? '#d97706' : '#15803d'),
               background: sig.tone === 'risk' ? 'rgba(220,38,38,0.06)' : sig.tone === 'edge' ? 'rgba(217,119,6,0.06)' : 'rgba(21,128,61,0.05)',
             }">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="zone-pill" :class="'zone-' + (sig.tone || 'right')" style="font-weight:700;">
                {{ sig.label }}
              </span>
              <span v-if="sig.realtime_only" class="tag" style="font-size:10.5px;color:#64748b;">仅实时辅助</span>
              <span style="font-size:12.5px;font-weight:600;">触发依据：{{ sig.reason }}</span>
            </div>
          </div>
          <div v-if="sig.bounce_warning"
               style="padding:5px 9px;border-radius:6px;background:#fef3c7;border:1px solid #f59e0b;color:#92400e;font-size:12px;font-weight:600;">
            {{ sig.bounce_warning }}
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;">
            <span class="muted">日频收盘事件统计：</span>
            <span v-for="(hz, i) in sig.horizons" :key="i" class="tag"
                  style="background:#fff;border-color:rgba(21,128,61,0.28);font-weight:600;">
              {{ hz.h }} 胜率 {{ hz.win }} · 中位 {{ hz.med }}<template v-if="hz.crash"> · 踩雷 {{ hz.crash }}</template><template v-if="hz.p75"> · P75 {{ hz.p75 }}</template>
            </span>
          </div>
          <div v-if="sig.t1_audit"
               style="padding:6px 10px;border-radius:6px;font-size:11.5px;display:flex;flex-direction:column;gap:3px;"
               :style="{
                 background: sig.t1_audit.regime_fit === 'warn' ? '#fef2f2' : sig.t1_audit.regime_fit === 'caution' ? '#fffbeb' : '#f0fdf4',
                 border: '1px solid ' + (sig.t1_audit.regime_fit === 'warn' ? '#fca5a5' : sig.t1_audit.regime_fit === 'caution' ? '#fcd34d' : '#bbf7d0'),
               }">
            <div>
              <strong>独立 T+1 实盘验真</strong>
              <span v-if="sig.t1_audit.strategy_version" class="tag" style="font-size:10px;margin:0 4px;">{{ sig.t1_audit.strategy_version }}</span>
              <span class="muted">（独立 {{ sig.t1_audit.dedup_n }} 事件 / 原始 {{ sig.t1_audit.raw_n }} 次 · {{ sig.t1_audit.cost_note }}）：</span>
              <span>{{ sig.t1_audit.overall }}</span>
            </div>
            <div v-if="sig.t1_audit.equal_month_note" class="muted" style="font-size:11.5px;">
              {{ sig.t1_audit.equal_month_note }}
            </div>
            <div :style="{ color: sig.t1_audit.regime_fit === 'warn' ? '#b91c1c' : sig.t1_audit.regime_fit === 'caution' ? '#b45309' : '#166534', fontWeight: 600 }">
              当前宏观【{{ sig.t1_audit.regime_label }}】适配：{{ sig.t1_audit.regime_text }}
            </div>
          </div>
        </div>
      </div>

      <!-- 顶部风险灯（top_risk_v1.0 · 严格盘后PIT隔离，零凌乱收编进 EmpiricalCard） -->
      <div v-if="mode === 'stock' && empirical.top_risk"
           class="callout"
           :class="empirical.top_risk.risk_level === 'RED' ? 'danger' : (empirical.top_risk.risk_level === 'ORANGE' || empirical.top_risk.risk_level === 'YELLOW') ? 'warn' : ''"
           style="margin:6px 0 10px;padding:8px 12px;display:flex;flex-direction:column;gap:4px;"
           :style="empirical.top_risk.risk_level === 'NONE' ? 'background:#f8fafc;border-color:#e2e8f0;' : ''">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span class="zone-pill"
                  :class="empirical.top_risk.risk_level === 'RED' ? 'zone-risk' : (empirical.top_risk.risk_level === 'ORANGE' || empirical.top_risk.risk_level === 'YELLOW') ? 'zone-edge' : 'zone-normal'">
              顶部风险灯：{{ empirical.top_risk.risk_label }}
            </span>
            <span class="tag" style="font-size:10.5px;color:#64748b;">
              {{ empirical.top_risk.rule_version }} · {{ empirical.top_risk.observation_tag }}
            </span>
          </div>
          <span class="muted" style="font-size:11px;" :title="'规则哈希 ' + empirical.top_risk.rule_hash">
            {{ empirical.top_risk.data_available_at }}
          </span>
        </div>
        <div v-if="empirical.top_risk.triggers && empirical.top_risk.triggers.length" style="font-size:12px;font-weight:600;">
          触发依据：{{ empirical.top_risk.triggers.join(' ； ') }}
        </div>
        <div style="font-size:12px;">
          <strong>仓位参考</strong>：{{ empirical.top_risk.position_guidance }}
        </div>
        <div v-if="empirical.top_risk.stats_note" class="muted" style="font-size:11.5px;">
          {{ empirical.top_risk.stats_note }}
        </div>
      </div>

      <div v-if="empirical.tech_telemetry"
           style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:4px 0 8px;font-size:11.5px;">
        <span class="muted">技术/业绩遥测：</span>
        <span v-if="empirical.tech_telemetry.bias20 !== null && empirical.tech_telemetry.bias20 !== undefined" class="tag">
          距MA20 {{ fmtSignedPct(empirical.tech_telemetry.bias20, 1) }}
        </span>
        <span v-if="empirical.tech_telemetry.bias60 !== null && empirical.tech_telemetry.bias60 !== undefined" class="tag">
          距MA60 {{ fmtSignedPct(empirical.tech_telemetry.bias60, 1) }}
        </span>
        <span v-if="empirical.tech_telemetry.vol_ratio !== null && empirical.tech_telemetry.vol_ratio !== undefined" class="tag">
          量比(vs20日) {{ empirical.tech_telemetry.vol_ratio.toFixed(2) }}
        </span>
        <span class="tag">MA60 {{ empirical.tech_telemetry.ma60_up ? '向上 ↗' : '走平/向下' }}</span>
        <span v-if="empirical.tech_telemetry.pb !== null && empirical.tech_telemetry.pb !== undefined" class="tag">
          PB {{ empirical.tech_telemetry.pb.toFixed(2) }}<template v-if="empirical.tech_telemetry.pb_cs_pct !== null && empirical.tech_telemetry.pb_cs_pct !== undefined">（全A {{ (empirical.tech_telemetry.pb_cs_pct * 100).toFixed(0) }}%）</template>
        </span>
        <span v-if="empirical.tech_telemetry.runup_2y !== null && empirical.tech_telemetry.runup_2y !== undefined" class="tag"
              :style="empirical.tech_telemetry.runup_2y >= 5 ? 'border-color:#fca5a5;background:#fef2f2;color:#b91c1c;font-weight:600;' : ''">
          近2年振幅 {{ empirical.tech_telemetry.runup_2y.toFixed(1) }}倍
        </span>
        <span v-if="empirical.tech_telemetry.dv_ttm !== null && empirical.tech_telemetry.dv_ttm !== undefined" class="tag">
          股息率 {{ empirical.tech_telemetry.dv_ttm.toFixed(2) }}%
        </span>
        <span v-if="empirical.tech_telemetry.roe !== null && empirical.tech_telemetry.roe !== undefined" class="tag">
          ROE {{ empirical.tech_telemetry.roe.toFixed(1) }}%
        </span>
        <span v-if="empirical.tech_telemetry.q_dedt_yi !== null && empirical.tech_telemetry.q_dedt_yi !== undefined" class="tag">
          单季扣非 {{ empirical.tech_telemetry.q_dedt_yi.toFixed(2) }}亿
        </span>
        <span v-if="empirical.tech_telemetry.q_dedt_qoq !== null && empirical.tech_telemetry.q_dedt_qoq !== undefined" class="tag">
          真单季扣非环比 {{ (empirical.tech_telemetry.q_dedt_qoq >= 0 ? '+' : '') + empirical.tech_telemetry.q_dedt_qoq.toFixed(1) }}%
        </span>
        <span v-if="empirical.tech_telemetry.q_dedt_slope !== null && empirical.tech_telemetry.q_dedt_slope !== undefined" class="tag">
          真单季斜率 {{ (empirical.tech_telemetry.q_dedt_slope >= 0 ? '+' : '') + empirical.tech_telemetry.q_dedt_slope.toFixed(1) }}pp
        </span>
        <span v-if="empirical.tech_telemetry.gm_qoq !== null && empirical.tech_telemetry.gm_qoq !== undefined" class="tag">
          毛利环比 {{ (empirical.tech_telemetry.gm_qoq >= 0 ? '+' : '') + empirical.tech_telemetry.gm_qoq.toFixed(1) }}pp
        </span>
      </div>

      <div class="chain-hl-grid" style="margin-top:8px;">
        <div style="display:flex;flex-direction:column;gap:8px;">
          <div v-for="d in dims" :key="d.key">
            <div style="display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:3px;">
              <strong>{{ d.label }} <small class="muted">（实证权重 {{ d.weightPct }}）</small></strong>
              <span class="mono-note">{{ d.val === null ? '–' : d.val.toFixed(1) + ' / 100' }}</span>
            </div>
            <div class="bar">
              <div class="bar-fill opp" :style="{ width: Math.min(100, Math.max(0, d.val || 0)) + '%' }"></div>
            </div>
          </div>
        </div>

        <div style="display:flex;flex-direction:column;gap:8px;">
          <div v-if="empirical.risk_flags && empirical.risk_flags.length" style="display:flex;flex-direction:column;gap:6px;">
            <div v-for="(rf, idx) in empirical.risk_flags" :key="idx"
                 class="callout" :class="rf.level === 'high' ? 'danger' : 'warn'" style="margin:0;padding:7px 10px;">
              <strong>[红牌] {{ rf.tag }}</strong>：{{ rf.detail }}
            </div>
          </div>
          <div v-else class="callout" style="margin:0;padding:7px 10px;">
            独立风险闸门未触发硬风险红牌；4 维分位用于底色体检与池内排序，具体买卖择时请以上方分型模型为主。
          </div>

          <details style="border:1px dashed var(--line);border-radius:8px;padding:6px 10px;background:#fafbfc;">
            <summary style="cursor:pointer;font-size:11.5px;color:var(--ink-3);user-select:none;">
              展开查看静态分档历史超额参考（仅按 {{ empirical.quintile_label }} + {{ empirical.risk_gate }} 统计，不含上方择时分型）
            </summary>
            <div class="kpi-row" style="margin:8px 0 2px;">
              <div class="kpi">
                <span class="kpi-label">静态同档样本</span>
                <strong>{{ empirical.sample_count ?? '–' }} 次</strong>
              </div>
              <div class="kpi">
                <span class="kpi-label">20日 / 60日超额胜率</span>
                <strong>{{ fmtPct(empirical.win_rate_20d) }} / {{ fmtPct(empirical.win_rate_60d) }}</strong>
              </div>
              <div class="kpi">
                <span class="kpi-label">60日中位数超额</span>
                <strong :class="(empirical.median_excess_60d ?? 0) >= 0 ? 'up' : 'down'">
                  {{ fmtSignedPct(empirical.median_excess_60d) }}
                </strong>
              </div>
              <div class="kpi">
                <span class="kpi-label">尾部10%最差超额</span>
                <strong class="down">{{ fmtSignedPct(empirical.p10_tail_60d, 1) }}</strong>
              </div>
              <div class="kpi">
                <span class="kpi-label">60日实证盈亏比</span>
                <strong>{{ empirical.empirical_rr_60d ? empirical.empirical_rr_60d.toFixed(2) + ' : 1' : '–' }}</strong>
              </div>
            </div>
          </details>
        </div>
      </div>

      <div v-if="empirical.local_temp"
           class="callout"
           :class="empirical.local_temp.resonance_tone === 'risk' ? 'danger' : empirical.local_temp.resonance_tone === 'edge' ? 'warn' : ''"
           style="margin:10px 0 0;padding:9px 12px;display:flex;flex-direction:column;gap:5px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong style="font-size:12.5px;">{{ empirical.local_temp.title }}</strong>
            <span class="zone-pill" :class="'zone-' + (empirical.local_temp.temp_tone || 'normal')">
              {{ empirical.local_temp.temp_label }}
            </span>
            <span v-for="(m, idx) in empirical.local_temp.metrics" :key="idx" class="tag">
              {{ m.label }} {{ m.value }}
            </span>
          </div>
          <span v-if="empirical.local_temp.resonance_badge"
                class="zone-pill"
                :class="'zone-' + (empirical.local_temp.resonance_tone || 'normal')">
            {{ empirical.local_temp.resonance_badge }}
          </span>
        </div>
        <div style="font-size:12px;line-height:1.5;">
          {{ empirical.local_temp.hint }}
        </div>
      </div>
    </div>
  `,
});
