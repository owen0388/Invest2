/** 极简 hash 路由：不引入 vue-router，路由表只有 8 个只读页面。 */
import { computed, ref } from "vue";

export type RouteName =
  | "cockpit"
  | "chains"
  | "chain"
  | "node"
  | "commodities"
  | "commodity"
  | "company"
  | "radar"
  | "boards"
  | "etfs"
  | "stocks"
  | "board"
  | "shadow"
  | "methodology";

export interface Route {
  name: RouteName;
  param: string;
}

function parse(hash: string): Route {
  const raw = hash.replace(/^#\/?/, "");
  const [head, param = ""] = raw.split("/");
  // 驾驶舱是默认首页：直接打开 /app 就应落到「每日机会与风险」
  const name = (head || "cockpit") as RouteName;
  return { name, param: decodeURIComponent(param) };
}

const current = ref<Route>(parse(window.location.hash));
const navDepth = ref(0);

window.addEventListener("hashchange", () => {
  current.value = parse(window.location.hash);
});

export function navigate(name: RouteName, param = ""): void {
  const nextHash = param ? `#/${name}/${param}` : `#/${name}`;
  if (window.location.hash !== nextHash) {
    navDepth.value += 1;
    window.location.hash = nextHash;
  }
}

export function goBack(fallback: RouteName = "cockpit"): void {
  if (navDepth.value > 0) {
    navDepth.value = Math.max(0, navDepth.value - 1);
    window.history.back();
  } else {
    navigate(fallback);
  }
}

export function useRoute() {
  return {
    route: computed(() => current.value),
    canGoBack: computed(() => navDepth.value > 0),
    navigate,
    goBack,
  };
}

export const PRIMARY_NAV: { name: RouteName; label: string }[] = [
  { name: "cockpit", label: "机会与风险驾驶舱" },
  { name: "chains", label: "产业链地图" },
  { name: "commodities", label: "商品周期雷达" },
  { name: "stocks", label: "个股全榜" },
];

export const MORE_NAV: { name: RouteName; label: string }[] = [
  { name: "radar", label: "板块雷达" },
  { name: "boards", label: "板块全榜" },
  { name: "etfs", label: "ETF 全榜" },
  { name: "shadow", label: "影子账本" },
  { name: "methodology", label: "口径与声明" },
];

export const NAV: { name: RouteName; label: string }[] = [
  ...PRIMARY_NAV,
  ...MORE_NAV,
];
