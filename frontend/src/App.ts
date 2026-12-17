/** 应用外壳：常驻状态条 + 导航 + 免责横幅 + 页面切换。 */
import { computed, defineComponent, onMounted, onUnmounted, ref } from "vue";
import { api } from "./api";
import type { MetaStatus } from "./api";
import StatusBar from "./components/StatusBar";
import KeyboardWizard, { openKeyboardWizard } from "./components/KeyboardWizard";
import { MORE_NAV, PRIMARY_NAV, useRoute } from "./lib/router";
import type { RouteName } from "./lib/router";
import {
  ensureTradeDates,
  isReplayMode,
  maxReplayDate,
  minReplayDate,
  replayDate,
  replayPresets,
  resetReplay,
  setReplayDate,
  showFuture,
  stepReplay,
} from "./lib/replay";
import Cockpit from "./views/Cockpit";
import Chains from "./views/Chains";
import ChainDetail from "./views/ChainDetail";
import NodeDetail from "./views/NodeDetail";
import Commodities from "./views/Commodities";
import CommodityDetail from "./views/CommodityDetail";
import CompanyDetail from "./views/CompanyDetail";
import Radar from "./views/Radar";
import Boards from "./views/Boards";
import Etfs from "./views/Etfs";
import Stocks from "./views/Stocks";
import BoardDetail from "./views/BoardDetail";
import Shadow from "./views/Shadow";
import Methodology from "./views/Methodology";

const VIEWS = {
  cockpit: Cockpit,
  chains: Chains,
  chain: ChainDetail,
  node: NodeDetail,
  commodities: Commodities,
  commodity: CommodityDetail,
  company: CompanyDetail,
  radar: Radar,
  boards: Boards,
  etfs: Etfs,
  stocks: Stocks,
  board: BoardDetail,
  shadow: Shadow,
  methodology: Methodology,
} as const;

export default defineComponent({
  name: "App",
  components: { StatusBar, KeyboardWizard },
  setup() {
    const { route, navigate } = useRoute();
    const status = ref<MetaStatus | null>(null);
    const error = ref("");
    const moreOpen = ref(false);
    let timer: number | undefined;

    function onDocClick() {
      if (moreOpen.value) moreOpen.value = false;
    }

    async function refresh() {
      try {
        status.value = await api.status();
        error.value = "";
      } catch (e) {
        error.value = (e as Error).message;
      }
    }

    onMounted(() => {
      refresh();
      void ensureTradeDates();
      timer = window.setInterval(refresh, 60_000);
      document.addEventListener("click", onDocClick);
    });
    onUnmounted(() => {
      if (timer) window.clearInterval(timer);
      document.removeEventListener("click", onDocClick);
    });

    const isMoreActive = computed(() => {
      const n = route.value.name;
      return MORE_NAV.some((m) => m.name === n) || n === "board";
    });

    const activeMoreLabel = computed(() => {
      const n = route.value.name;
      if (n === "board") return "板块详情";
      const found = MORE_NAV.find((m) => m.name === n);
      return found ? found.label : "";
    });

    function toggleMore(ev: Event) {
      ev.stopPropagation();
      moreOpen.value = !moreOpen.value;
    }

    function goMore(name: RouteName) {
      moreOpen.value = false;
      navigate(name);
    }

    const current = computed(() => VIEWS[route.value.name] ?? Cockpit);
    const viewProps = computed(() => {
      const r = route.value;
      if (r.name === "board") return { boardId: r.param };
      if (r.name === "chain") return { chainId: r.param };
      if (r.name === "node") return { nodeKey: r.param };
      if (r.name === "commodity") return { commodityKey: r.param };
      if (r.name === "company") return { tsCode: r.param };
      return {};
    });

    const replayKey = computed(() => `${replayDate.value || "live"}:${showFuture.value ? 1 : 0}`);
    function onDateInput(ev: Event) {
      const val = (ev.target as HTMLInputElement)?.value || "";
      setReplayDate(val);
    }

    return {
      route, navigate, status, error, current, viewProps, PRIMARY_NAV, MORE_NAV,
      moreOpen, isMoreActive, activeMoreLabel, toggleMore, goMore, openKeyboardWizard,
      replayDate, showFuture, isReplayMode, minReplayDate, maxReplayDate,
      replayPresets, replayKey, onDateInput, setReplayDate, stepReplay, resetReplay,
    };
  },
  template: `
    <div class="app">
      <StatusBar :status="status" :error="error" />
      <div class="disclaimer-bar">
        本看板为研究观察工具，候选信号未经干净样本外确认，不构成任何投资建议
      </div>
      <header class="topbar">
        <div class="brand" @click="navigate('cockpit')">
          <span class="brand-mark">I2</span>
          <span class="brand-text">Invest 2.0 <em>研究观察台</em></span>
        </div>
        <nav class="nav">
          <a v-for="item in PRIMARY_NAV" :key="item.name"
             :class="{
               active: route.name === item.name
                 || (item.name === 'stocks' && route.name === 'company')
                 || (item.name === 'chains' && (route.name === 'chain' || route.name === 'node'))
                 || (item.name === 'commodities' && route.name === 'commodity')
             }"
             @click="navigate(item.name)">{{ item.label }}</a>
          <div class="nav-more">
            <a :class="{ active: isMoreActive || moreOpen }" @click="toggleMore">
              更多工具<span v-if="activeMoreLabel" class="muted" style="font-size:11px;margin-left:3px;">· {{ activeMoreLabel }}</span> ▾
            </a>
            <div v-if="moreOpen" class="nav-dropdown" @click.stop>
              <a v-for="item in MORE_NAV" :key="item.name"
                 :class="{ active: route.name === item.name || (item.name === 'boards' && route.name === 'board') }"
                 @click="goMore(item.name)">{{ item.label }}</a>
            </div>
          </div>
        </nav>
        <div style="display:flex;align-items:center;gap:8px;margin-left:auto;font-size:12px;">
          <button type="button" class="btn ghost kw-trigger"
                  title="任意页面直接敲股票拼音首字母或代码即可直达（如 gzmt / zwjd / 600519）"
                  @click.stop="openKeyboardWizard('')">
            ⌨ 敲字母找股
          </button>
          <span class="muted">历史回放</span>
          <input type="date"
                 :value="replayDate || maxReplayDate"
                 :min="minReplayDate"
                 :max="maxReplayDate"
                 @change="onDateInput"
                 style="padding:3px 6px;border:1px solid var(--border);border-radius:6px;font-size:12px;background:var(--card);color:var(--text);" />
          <button v-if="isReplayMode" type="button" class="btn ghost" style="padding:3px 8px;font-size:11.5px;" @click="resetReplay">最新</button>
        </div>
      </header>

      <div v-if="isReplayMode"
           class="callout warn"
           style="margin:0;border-radius:0;border-left:0;border-right:0;padding:8px 20px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:12.5px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <strong>⏱ 历史回放模式：锚定 {{ replayDate }}</strong>
          <button type="button" class="btn ghost" style="padding:2px 8px;font-size:11.5px;" @click="stepReplay(-1)">◀ 上一交易日</button>
          <button type="button" class="btn ghost" style="padding:2px 8px;font-size:11.5px;" @click="stepReplay(1)">下一交易日 ▶</button>
          <select style="padding:2px 6px;border:1px solid var(--border);border-radius:6px;font-size:11.5px;background:var(--card);"
                  @change="onDateInput">
            <option value="">经典复盘节点…</option>
            <option v-for="p in replayPresets" :key="p.date" :value="p.date" :selected="p.date === replayDate">{{ p.label }}</option>
          </select>
        </div>
        <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;font-weight:600;">
            <input type="checkbox" v-model="showFuture" />
            显示后续真实走势（T+5 / T+20 复盘验证）
          </label>
          <button type="button" class="btn" style="padding:3px 10px;font-size:11.5px;" @click="resetReplay">退出回放 · 回到最新</button>
        </div>
      </div>

      <main class="content">
        <component :is="current" v-bind="viewProps" :key="replayKey" />
      </main>

      <KeyboardWizard />

      <footer class="footer">
        <span>数据全部来自本地数据湖（Layer 1–5），接口只读；影子账本仅由调度脚本追加。</span>
        <span v-if="status" class="mono-note">锚点 {{ status.anchor_date }} · 检查 {{ status.checked_at.slice(0, 19) }}Z</span>
      </footer>
    </div>
  `,
});
