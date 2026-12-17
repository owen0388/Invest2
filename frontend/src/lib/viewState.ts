/** 列表页筛选条件与滚动位置持久化（返回上一页不丢筛选，刷新页面同标签页亦保留）。 */
import { reactive, watch } from "vue";

const STORAGE_KEY = "invest2_view_state_v1";

export interface StocksViewState {
  boardId: string;
  role: string;
  rhythm: string;
  riskOnly: boolean;
  dedup: boolean;
  qualityOnly: boolean;
  keyword: string;
  sort: string;
  order: string;
  page: number;
  scrollY: number;
}

export interface CockpitViewState {
  caliber: string;
  level: string;
  style: string;
  execOnly: boolean;
  open: Record<string, boolean>;
  showAll: Record<string, boolean>;
  scrollY: number;
}

export interface ChainsViewState {
  style: string;
  scrollY: number;
}

export interface CommoditiesViewState {
  group: string;
  signalFilter: string;
  keyword: string;
  scrollY: number;
}

interface AllViewStates {
  stocks: StocksViewState;
  cockpit: CockpitViewState;
  chains: ChainsViewState;
  commodities: CommoditiesViewState;
}

function defaultStates(): AllViewStates {
  return {
    stocks: {
      boardId: "",
      role: "",
      rhythm: "",
      riskOnly: false,
      dedup: true,
      qualityOnly: true,
      keyword: "",
      sort: "composite_score",
      order: "desc",
      page: 1,
      scrollY: 0,
    },
    cockpit: {
      caliber: "sw_upper_bound",
      level: "L2",
      style: "",
      execOnly: false,
      open: {},
      showAll: {},
      scrollY: 0,
    },
    chains: {
      style: "",
      scrollY: 0,
    },
    commodities: {
      group: "",
      signalFilter: "",
      keyword: "",
      scrollY: 0,
    },
  };
}

function loadPersisted(): AllViewStates {
  const base = defaultStates();
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return base;
    const parsed = JSON.parse(raw) as Partial<AllViewStates>;
    if (parsed.stocks) Object.assign(base.stocks, parsed.stocks);
    if (parsed.cockpit) Object.assign(base.cockpit, parsed.cockpit);
    if (parsed.chains) Object.assign(base.chains, parsed.chains);
    if (parsed.commodities) Object.assign(base.commodities, parsed.commodities);
  } catch {
    // 隐私模式或存储受限时自动退回纯内存持久化
  }
  return base;
}

const store = reactive<AllViewStates>(loadPersisted());

watch(
  store,
  (val) => {
    try {
      window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(val));
    } catch {
      // ignore quota/security errors
    }
  },
  { deep: true },
);

export const stocksState = store.stocks;
export const cockpitState = store.cockpit;
export const chainsState = store.chains;
export const commoditiesState = store.commodities;

export function resetStocksState(): void {
  Object.assign(store.stocks, defaultStates().stocks);
}
