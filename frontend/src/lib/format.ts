/** 展示格式化与状态配色。所有 0–100 数值都是「状态分位」，不是预测收益。 */

export function pct(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return `${(v * 100).toFixed(digits)}%`;
}

export function pp(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const s = (v * 100).toFixed(digits);
  return `${v > 0 ? "+" : ""}${s}pp`;
}

export function num(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toFixed(digits);
}

export function score(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toFixed(0);
}

export function money(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  if (Math.abs(v) >= 1e8) return `${(v / 1e8).toFixed(2)} 亿`;
  if (Math.abs(v) >= 1e4) return `${(v / 1e4).toFixed(1)} 万`;
  return v.toFixed(0);
}

/**
 * Tushare 的成交额字段（`stock_daily.amount` / `etf_daily.amount` /
 * `index_daily.amount`）单位是**千元**，直接丢给 money() 会缩小 1000 倍。
 * 显式带量纲，避免调用方猜。
 */
export function moneyFromQian(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return money(v * 1e3);
}

/**
 * Tushare 的市值字段（`stock_daily_basic.circ_mv` / `total_mv`）单位是**万元**，
 * 直接丢给 money() 会缩小 10000 倍。
 */
export function moneyFromWan(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return money(v * 1e4);
}

/** 状态分位配色：越高越强（但不是「该买」）。 */
export function scoreTone(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "tone-na";
  if (v >= 80) return "tone-hot";
  if (v >= 60) return "tone-warm";
  if (v >= 40) return "tone-mid";
  if (v >= 20) return "tone-cool";
  return "tone-cold";
}

/** 估值分位：越高越贵，用相反的语义配色。 */
export function valueTone(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "tone-na";
  if (v >= 80) return "tone-expensive";
  if (v <= 20) return "tone-cheap";
  return "tone-mid";
}

export function zoneTone(zone: string): string {
  if (zone.includes("进场")) return "zone-entry";
  if (zone.includes("持仓")) return "zone-hold";
  if (zone.includes("出场")) return "zone-exit";
  return "zone-watch";
}

export function riskList(tags: string | null | undefined): string[] {
  if (!tags) return [];
  return tags.split("、").filter(Boolean);
}

export function roleList(tags: string | null | undefined): string[] {
  if (!tags) return [];
  return tags.split(",").filter(Boolean);
}

export const ROLE_LABEL: Record<string, string> = {
  leader: "领涨龙头",
  core: "核心中军",
  elastic: "业绩弹性",
  follow: "板块跟随",
  excluded: "财务排雷",
};

export function roleNames(tags: string | null | undefined, sep = " / "): string {
  const list = roleList(tags);
  if (!list.length) return "–";
  return list.map((t) => ROLE_LABEL[t] || t).join(sep);
}

export const CALIBER_LABEL: Record<string, string> = {
  csi_exact: "中证精确（csi_exact）",
  sw_upper_bound: "申万上界（sw_upper_bound）",
};
