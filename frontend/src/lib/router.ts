/** 极简 hash 路由：不引入 vue-router，路由表只有 8 个只读页面。 */
import { computed, ref } from "vue";

export type RouteName =
  | "cockpit"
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

window.addEventListener("hashchange", () => {
  current.value = parse(window.location.hash);
});

export function navigate(name: RouteName, param = ""): void {
  window.location.hash = param ? `#/${name}/${param}` : `#/${name}`;
}

export function useRoute() {
  return {
    route: computed(() => current.value),
    navigate,
  };
}

export const NAV: { name: RouteName; label: string }[] = [
  { name: "cockpit", label: "机会与风险驾驶舱" },
  { name: "radar", label: "板块雷达" },
  { name: "boards", label: "板块全榜" },
  { name: "etfs", label: "ETF 全榜" },
  { name: "stocks", label: "个股全榜" },
  { name: "shadow", label: "影子账本" },
  { name: "methodology", label: "口径与声明" },
];
