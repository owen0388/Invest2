/** 应用外壳：常驻状态条 + 导航 + 免责横幅 + 页面切换。 */
import { computed, defineComponent, onMounted, onUnmounted, ref } from "vue";
import { api } from "./api";
import type { MetaStatus } from "./api";
import StatusBar from "./components/StatusBar";
import { NAV, useRoute } from "./lib/router";
import Cockpit from "./views/Cockpit";
import Chains from "./views/Chains";
import ChainDetail from "./views/ChainDetail";
import NodeDetail from "./views/NodeDetail";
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
  components: { StatusBar },
  setup() {
    const { route, navigate } = useRoute();
    const status = ref<MetaStatus | null>(null);
    const error = ref("");
    let timer: number | undefined;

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
      timer = window.setInterval(refresh, 60_000);
    });
    onUnmounted(() => {
      if (timer) window.clearInterval(timer);
    });

    const current = computed(() => VIEWS[route.value.name] ?? Cockpit);
    const viewProps = computed(() => {
      const r = route.value;
      if (r.name === "board") return { boardId: r.param };
      if (r.name === "chain") return { chainId: r.param };
      if (r.name === "node") return { nodeKey: r.param };
      if (r.name === "company") return { tsCode: r.param };
      return {};
    });

    return { route, navigate, status, error, current, viewProps, NAV };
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
          <a v-for="item in NAV" :key="item.name"
             :class="{
               active: route.name === item.name
                 || (item.name === 'boards' && route.name === 'board')
                 || (item.name === 'chains' && (route.name === 'chain' || route.name === 'node' || route.name === 'company'))
             }"
             @click="navigate(item.name)">{{ item.label }}</a>
        </nav>
      </header>

      <main class="content">
        <component :is="current" v-bind="viewProps" />
      </main>

      <footer class="footer">
        <span>数据全部来自本地数据湖（Layer 1–5），接口只读；影子账本仅由调度脚本追加。</span>
        <span v-if="status" class="mono-note">锚点 {{ status.anchor_date }} · 检查 {{ status.checked_at.slice(0, 19) }}Z</span>
      </footer>
    </div>
  `,
});
