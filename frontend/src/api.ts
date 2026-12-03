/** 只读 API 客户端。所有响应都带着口径声明，前端只负责原样展示，不改写文案。 */

export interface Envelope {
  benchmark_disclaimer?: string;
  disclaimer?: string;
  percentile_hint?: string;
}

export interface BoardRow extends Envelope {
  trade_date: string;
  board_id: string;
  caliber: string;
  level: string;
  board_name: string;
  strength_pct: number | null;
  trend20_pct: number | null;
  trend60_pct: number | null;
  breadth_pct: number | null;
  crowding_pct: number | null;
  turn_pct: number | null;
  valuation_pct: number | null;
  ep_pct: number | null;
  ret20: number | null;
  ret60: number | null;
  drawdown60: number | null;
  up_ratio: number | null;
  above_ma20_ratio: number | null;
  valid_member_count: number | null;
  pb_med: number | null;
  ep_med: number | null;
  turn_med: number | null;
  amt_share: number | null;
  etf_code: string | null;
  etf_name: string | null;
  executable: boolean;
  cash_slot_share: number;
  overlap: number | null;
  amount_ma20: number | null;
  pool_rank: number | null;
  pool_size: number | null;
  zone_status: string;
  weeks_in_pool: number;
  in_pool: boolean;
  pool_as_of: string;
  pool_next: string;
}

export interface EtfRow extends Envelope {
  trade_date: string;
  board_id: string;
  board_name: string;
  caliber: string;
  level: string;
  etf_code: string;
  etf_name: string;
  status: string;
  overlap: number | null;
  amount_ma20: number | null;
  listed_days: number | null;
  ret20: number | null;
  ret60: number | null;
  dd20: number | null;
  amt20: number | null;
  close: number | null;
  premium: number | null;
  board_deviation: number | null;
  executable: boolean;
  cost_hint_annual: number;
  etf_board_key: string;
  strength_pct: number | null;
  trend20_pct: number | null;
  valuation_pct: number | null;
  crowding_pct: number | null;
}

export interface StockRow extends Envelope {
  trade_date: string;
  board_id: string;
  ts_code: string;
  name: string | null;
  is_leader: boolean;
  is_core: boolean;
  is_elastic: boolean;
  is_follow: boolean;
  is_excluded: boolean;
  role_tags: string;
  risk_tags: string;
  ret20: number | null;
  ret20_pct: number | null;
  dd20: number | null;
  circ_mv: number | null;
  amt20: number | null;
  amt_pct: number | null;
  pb: number | null;
  ep: number | null;
  pb_pct: number | null;
  ep_pct: number | null;
  pe_ttm: number | null;
  dv_ratio: number | null;
  np_yoy: number | null;
  elastic_np_pct: number | null;
  roe_yearly: number | null;
  price: number | null;
  v_close_fwd: number | null;
}

export interface ListResponse<T> extends Envelope {
  total: number;
  rows: T[];
  sort?: string;
  order?: string;
}

export interface MetaStatus extends Envelope {
  anchor_date: string | null;
  oos_label?: string | null;
  checked_at: string;
  stale: boolean;
  reasons: string[];
  tables: {
    name: string;
    layer: string;
    rows: number;
    last_date: string | null;
    age_days: number | null;
    stale: boolean;
    reason: string;
  }[];
  caliber_diff: {
    trade_date?: string;
    diff_pp?: number | null;
    abs_diff_pp?: number | null;
    threshold_pp?: number | null;
    alert?: boolean;
    over_streak?: number;
  };
  market_state: { state: string; trend60: number | null; as_of?: string };
  labels: { burned_oos: string; shadow_live: string; burned_oos_window: string[] };
}

export interface RadarZone {
  entry: BoardRow[];
  hold: BoardRow[];
  exit: BoardRow[];
  watch: BoardRow[];
}

export interface Radar extends Envelope {
  anchor_date: string;
  oos_label: string;
  pool: {
    rebalance_date?: string;
    next_date?: string;
    holdings?: string[];
    turnover?: number | null;
    segment?: string;
  };
  counts: { entry: number; hold: number; exit: number; watch: number };
  zones: RadarZone;
  cash_slot_share_avg: number;
  executable_boards: number;
  total_boards: number;
  signal_note: string;
}

export interface CockpitBoard {
  trade_date: string;
  board_id: string;
  board_name: string;
  caliber: string;
  level: string;
  style: string;
  zone_label: string;
  zone_subtitle: string;
  opportunity_readiness: number;
  risk_level: number;
  cond_val_low: boolean;
  cond_crowd_low: boolean;
  cond_trend_turn: boolean;
  cond_breadth_up: boolean;
  cond_flow_ok: boolean;
  flag_crowd_high: boolean;
  flag_accel_high: boolean;
  flag_breadth_div: boolean;
  flag_leader_drop: boolean;
  q_pb: number | null;
  q_ep: number | null;
  q_dv: number | null;
  q_amt_share: number | null;
  q_mf: number | null;
  q_margin: number | null;
  ret20: number | null;
  above_ma20_ratio: number | null;
  leader_ret5: number | null;
  pool_zone: string;
  pool_rank: number | null;
  weeks_in_pool: number;
  in_pool: boolean;
  etf_code: string | null;
  etf_name: string | null;
  overlap: number | null;
  board_deviation: number | null;
  executable: boolean;
  met_conditions: string;
  missing_conditions: string;
  wait_for_trigger: string;
}

export interface CockpitGroup {
  zone_label: string;
  zone_subtitle: string;
  count: number;
  boards: CockpitBoard[];
}

export interface Cockpit extends Envelope {
  anchor_date: string;
  oos_label: string;
  market_state: { state: string; trend60: number | null; as_of?: string };
  filters: Record<string, unknown>;
  counts: Record<string, number>;
  total: number;
  total_all: number;
  style_counts: Record<string, number>;
  executable_boards: number;
  zones: CockpitGroup[];
  cockpit_note: string;
  zone_rule_note: string;
  signal_note: string;
}

export interface ZoneStat {
  zone_label: string;
  n: number;
  n_20d: number;
  n_60d: number;
  win_rate_20d: number | null;
  avg_ret_20d: number | null;
  odds_20d: number | null;
  win_rate_60d: number | null;
  avg_ret_60d: number | null;
  odds_60d: number | null;
  status: string;
}

export interface CockpitStats extends Envelope {
  anchor_date: string | null;
  shadow: {
    status: string;
    start: string;
    days: number;
    samples: number;
    min_samples: number;
    zones: ZoneStat[];
    note?: string;
  };
  cockpit_note: string;
}

export interface SeriesPoint {
  trade_date: string;
  close?: number | null;
  ma20?: number | null;
  ma60?: number | null;
  ret20?: number | null;
  ret60?: number | null;
  drawdown60?: number | null;
  up_ratio?: number | null;
  above_ma20_ratio?: number | null;
  new_high_20_ratio?: number | null;
  valid_member_count?: number | null;
}

export interface CockpitHistoryPoint {
  trade_date: string;
  zone_label: string;
  zone_subtitle: string;
  opportunity_readiness: number;
  risk_level: number;
  cond_val_low: boolean;
  cond_crowd_low: boolean;
  cond_trend_turn: boolean;
  cond_breadth_up: boolean;
  cond_flow_ok: boolean;
  flag_crowd_high: boolean;
  flag_accel_high: boolean;
  flag_breadth_div: boolean;
  flag_leader_drop: boolean;
  met_conditions: string;
  missing_conditions: string;
  wait_for_trigger: string;
}

export interface BoardDetail extends Envelope {
  board_id: string;
  anchor_date: string;
  oos_label: string;
  info: BoardRow;
  trend: SeriesPoint[];
  breadth: SeriesPoint[];
  etfs: EtfRow[];
  roles: StockRow[];
  news: { trade_date: string; news_count: number; titles: string }[];
  pool_track: { rebalance_date: string; in_pool: boolean; turnover: number | null; segment: string; oos_label: string }[];
  reference: { rows: Record<string, unknown>[]; note?: string };
  cockpit?: CockpitBoard;
  cockpit_history?: CockpitHistoryPoint[];
  price_note: string;
}

export interface Methodology extends Envelope {
  benchmark: { code: string; caliber: string; disclaimer: string };
  price_division: { price_set: string; source: string; caliber: string; used_for: string; equivalent?: string }[];
  price_division_note: string;
  cost_assumptions: string;
  vehicle_evidence: {
    status: string;
    segment?: string;
    rows?: {
      label: string;
      vehicle_key: string;
      net_excess_pct: number;
      gross_excess_pct: number;
      cost_drag_pct: number;
      gap_vs_board_pp?: number | null;
      cash_slot_pct?: number | null;
    }[];
    etf_gap_annual?: number | null;
    etf_cash_slot_pct?: number | null;
    note?: string;
  };
  etf_deviation_note: string;
  cockpit_note: string;
  zone_rule_note: string;
  signal: string;
  roles: string;
  labels: { burned_oos_window: string[]; burned_oos: string; shadow_live: string };
  percentile_hint: string;
  disclaimer: string;
  forbidden_fields: string[];
  allowed_fields: string[];
}

const BASE = "";

async function get<T>(path: string, params?: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
  const qs = params
    ? "?" +
      Object.entries(params)
        .filter(([, v]) => v !== undefined && v !== null && v !== "")
        .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
        .join("&")
    : "";
  const res = await fetch(`${BASE}${path}${qs}`, { headers: { Accept: "application/json" }, signal });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status} ${path}: ${text.slice(0, 200)}`);
  }
  return (await res.json()) as T;
}

export function isAbortError(e: unknown): boolean {
  return Boolean(e && typeof e === "object" && (e as { name?: string }).name === "AbortError");
}

export const api = {
  status: (signal?: AbortSignal) => get<MetaStatus>("/api/meta/status", undefined, signal),
  radar: (p?: Record<string, unknown>, signal?: AbortSignal) => get<Radar>("/api/radar", p, signal),
  boards: (p: Record<string, unknown>, signal?: AbortSignal) => get<ListResponse<BoardRow>>("/api/rankings/boards", p, signal),
  etfs: (p: Record<string, unknown>, signal?: AbortSignal) => get<ListResponse<EtfRow>>("/api/rankings/etfs", p, signal),
  stocks: (p: Record<string, unknown>, signal?: AbortSignal) => get<ListResponse<StockRow>>("/api/rankings/stocks", p, signal),
  board: (id: string, days?: number, signal?: AbortSignal) =>
    get<BoardDetail>(`/api/boards/${encodeURIComponent(id)}`, days ? { days } : undefined, signal),
  shadow: (signal?: AbortSignal) =>
    get<{ rows: Record<string, unknown>[]; total: number; label?: string; note?: string }>("/api/shadow/ledger", undefined, signal),
  methodology: (signal?: AbortSignal) => get<Methodology>("/api/methodology", undefined, signal),
  cockpit: (p?: Record<string, unknown>, signal?: AbortSignal) => get<Cockpit>("/api/cockpit", p, signal),
  cockpitStats: (signal?: AbortSignal) => get<CockpitStats>("/api/cockpit/stats", undefined, signal),
};
