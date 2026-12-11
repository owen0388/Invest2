/** 全站近 5 年历史回放（时间旅行）全局状态。 */
import { computed, ref } from "vue";

export interface ReplayPreset {
  date: string;
  label: string;
}

export const replayDate = ref(""); // 空字符串 = 最新交易日
export const showFuture = ref(false); // false = 盲测练手（隐藏未来）；true = 验证复盘（显示 T+5/T+20 与后续曲线）
export const tradeDates = ref<string[]>([]);
export const replayPresets = ref<ReplayPreset[]>([]);
export const minReplayDate = ref("");
export const maxReplayDate = ref("");

export const isReplayMode = computed(() => Boolean(replayDate.value));

let loaded = false;

export async function ensureTradeDates(): Promise<void> {
  if (loaded) return;
  loaded = true;
  try {
    const res = await fetch("/api/meta/trade_dates", { headers: { Accept: "application/json" } });
    if (!res.ok) return;
    const data = (await res.json()) as {
      dates?: string[];
      min_date?: string;
      max_date?: string;
      presets?: ReplayPreset[];
    };
    tradeDates.value = data.dates || [];
    minReplayDate.value = data.min_date || "";
    maxReplayDate.value = data.max_date || "";
    replayPresets.value = data.presets || [];
  } catch {
    loaded = false;
  }
}

export function setReplayDate(d: string): void {
  const clean = (d || "").trim().slice(0, 10);
  if (!clean || (maxReplayDate.value && clean >= maxReplayDate.value)) {
    replayDate.value = "";
    return;
  }
  const dates = tradeDates.value;
  if (dates.length) {
    // 自动对齐到 <= clean 的最近交易日
    let matched = dates[0];
    for (let i = dates.length - 1; i >= 0; i--) {
      if (dates[i] <= clean) {
        matched = dates[i];
        break;
      }
    }
    replayDate.value = matched >= dates[dates.length - 1] ? "" : matched;
  } else {
    replayDate.value = clean;
  }
}

export function stepReplay(delta: number): void {
  const dates = tradeDates.value;
  if (!dates.length) return;
  const cur = replayDate.value || dates[dates.length - 1];
  let idx = dates.indexOf(cur);
  if (idx < 0) idx = dates.length - 1;
  const nxt = Math.max(0, Math.min(dates.length - 1, idx + delta));
  replayDate.value = nxt >= dates.length - 1 ? "" : dates[nxt];
}

export function resetReplay(): void {
  replayDate.value = "";
  showFuture.value = false;
}
