/** 模块 5：全局口径常驻页。 */
import { defineComponent, onMounted, ref } from "vue";
import { api } from "../api";
import type { Methodology } from "../api";

export default defineComponent({
  name: "MethodologyView",
  setup() {
    const data = ref<Methodology | null>(null);
    const error = ref("");
    onMounted(async () => {
      try {
        data.value = await api.methodology();
      } catch (e) {
        error.value = (e as Error).message;
      }
    });
    return { data, error };
  },
  template: `
    <section class="page">
      <header class="page-head">
        <div>
          <h1>口径与声明</h1>
          <p class="sub">这一页的内容不允许在别处改写；所有数字的解释都以这里为准</p>
        </div>
      </header>

      <div v-if="error" class="panel danger">{{ error }}</div>

      <template v-if="data">
        <div class="panel">
          <h2>基准口径（全看板统一）</h2>
          <div class="callout warn">{{ data.benchmark.disclaimer }}</div>
          <p class="muted">基准：{{ data.benchmark.code }} · {{ data.benchmark.caliber }}</p>
        </div>

        <div class="panel">
          <h2>三套价格分工（P7 锁定，不得混用）</h2>
          <table class="dt">
            <thead>
              <tr><th>用途</th><th>取价来源</th><th>口径</th><th>用在哪</th></tr>
            </thead>
            <tbody>
              <tr v-for="p in data.price_division" :key="p.price_set">
                <td>{{ p.price_set }}</td>
                <td><code>{{ p.source }}</code></td>
                <td>{{ p.caliber }}</td>
                <td>{{ p.used_for }}</td>
              </tr>
            </tbody>
          </table>
          <p class="muted">{{ data.price_division_note }}</p>
        </div>

        <div class="panel">
          <h2>驾驶舱：透明条件度，不是黑盒评分</h2>
          <p>{{ data.cockpit_note }}</p>
          <p class="mono-note">{{ data.zone_rule_note }}</p>
        </div>

        <div class="panel">
          <h2>「对板指偏离」是什么（不是跟踪误差）</h2>
          <p>{{ data.etf_deviation_note }}</p>
        </div>

        <div class="panel">
          <h2>成本假设</h2>
          <p>{{ data.cost_assumptions }}</p>
        </div>

        <div class="panel" v-if="data.vehicle_evidence && data.vehicle_evidence.status === 'ok'">
          <h2>载体对比（IS 段，2026-11-30 修复后重跑）</h2>
          <table class="dt">
            <thead>
              <tr><th>载体</th><th>毛超额</th><th>成本拖累</th><th>净超额</th><th>相对板指</th></tr>
            </thead>
            <tbody>
              <tr v-for="r in data.vehicle_evidence.rows" :key="r.label">
                <td>{{ r.label }}</td>
                <td>{{ r.gross_excess_pct > 0 ? '+' : '' }}{{ r.gross_excess_pct.toFixed(2) }}pp</td>
                <td>{{ r.cost_drag_pct.toFixed(2) }}pp</td>
                <td>{{ r.net_excess_pct > 0 ? '+' : '' }}{{ r.net_excess_pct.toFixed(2) }}pp</td>
                <td>{{ r.gap_vs_board_pp === null || r.gap_vs_board_pp === undefined ? '—'
                  : (r.gap_vs_board_pp > 0 ? '+' : '') + r.gap_vs_board_pp.toFixed(2) + 'pp' }}</td>
              </tr>
            </tbody>
          </table>
          <p class="muted">{{ data.vehicle_evidence.note }}</p>
          <p class="muted" v-if="data.vehicle_evidence.etf_gap_annual !== null && data.vehicle_evidence.etf_gap_annual !== undefined">
            ETF 相对板指的历史缺口：{{ (data.vehicle_evidence.etf_gap_annual * 100).toFixed(2) }}pp/年，
            其中 {{ data.vehicle_evidence.etf_cash_slot_pct }}% 的板块-期没有可执行 ETF、只能持现金。
          </p>
        </div>

        <div class="panel">
          <h2>信号状态</h2>
          <p>{{ data.signal }}</p>
        </div>

        <div class="panel">
          <h2>角色定义</h2>
          <p>{{ data.roles }}</p>
        </div>

        <div class="panel">
          <h2>标签与分位口径</h2>
          <ul class="plain-list">
            <li>BURNED_OOS 区间：{{ data.labels.burned_oos_window[0] }} ~ {{ data.labels.burned_oos_window[1] }}
              ——该区间已被历史研究看过，不是干净样本外。</li>
            <li>影子账本标签：{{ data.labels.shadow_live }} ——上线后只增不改的现场冻结记录。</li>
            <li>{{ data.percentile_hint }}。</li>
          </ul>
        </div>

        <div class="panel">
          <h2>负面清单（这些字段不会出现在任何接口里）</h2>
          <p class="mono-note">{{ data.forbidden_fields.join(" / ") }}</p>
          <h2 style="margin-top:16px">放行的客观字段</h2>
          <p class="mono-note">{{ data.allowed_fields.join(" / ") }}</p>
        </div>

        <div class="panel note-panel">
          <p><strong>{{ data.disclaimer }}</strong></p>
        </div>
      </template>
    </section>
  `,
});
