/** 只读 API 客户端。所有响应都带着口径声明，前端只负责原样展示，不改写文案。 */
import { replayDate, showFuture } from "./lib/replay";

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
  rhythm_code?: string | null;
  rhythm_label?: string | null;
  is_prime_right?: boolean;
  prime_right_tag?: string | null;
  prime_right_horizons?: string | null;
  strategy_label?: string | null;
  strategy_summary?: string | null;
  strategy_signals?: StrategySignal[];
  valuation_odds?: number | null;
  fundamental_accel?: number | null;
  composite_score?: number | null;
  board_sync_tag?: string | null;
  board_sync_tone?: string | null;
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
}

export interface ListResponse<T> extends Envelope {
  total: number;
  rows: T[];
  sort?: string;
  order?: string;
  market_regime?: MarketRegime | null;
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
  rhythm_code?: string | null;
  rhythm_label?: string | null;
  empirical_quintile?: number | null;
  is_prime_left?: boolean;
  is_prime_right?: boolean;
  prime_right_tag?: string | null;
  prime_right_horizons?: string | null;
  strategy_signals?: StrategySignal[];
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
}

export interface CockpitGroup {
  zone_label: string;
  zone_subtitle: string;
  count: number;
  boards: CockpitBoard[];
}

export interface RhythmRadarItem {
  board_id?: string;
  board_name?: string;
  caliber?: string;
  level?: string;
  style?: string;
  executable?: boolean;
  etf_code?: string | null;
  chain_id?: string;
  node_id?: string;
  chain_name?: string;
  node_name?: string;
  ts_code?: string;
  name?: string;
  valuation_odds?: number | null;
  composite_score?: number | null;
  quintile: number;
  risk_gate?: string;
  rhythm_code: string;
  rhythm_label: string;
  win_rate_60d?: number | null;
  p10_tail_60d?: number | null;
  empirical_rr_60d?: number | null;
}

export interface MarketRegime {
  trade_date: string;
  n_boards: number;
  panic_cnt: number;
  cap_cnt: number;
  left_cnt: number;
  right_cnt: number;
  overheat_cnt: number;
  panic_ratio: number;
  overheat_ratio: number;
  hs300_close: number | null;
  hs300_ma60: number | null;
  mkt_regime_code: string;
  mkt_regime_label: string;
  amt_pct250: number | null;
  vol_regime_label: string;
  pb_pct750: number | null;
  pb_regime_label: string;
  rzye_chg20_pct: number | null;
  margin_regime_label: string;
  style_regime_label: string;
  panic_regime_code: string;
  panic_regime_label: string;
  capitulation_grade: string;
  capitulation_tone: string;
  roll20_right_n: number;
  roll20_right_win5: number | null;
  roll20_right_med5: number | null;
  roll20_right_crash5: number | null;
  roll20_left_n: number;
  roll20_left_win5: number | null;
  roll20_left_med5: number | null;
  roll20_cap_n: number;
  roll20_cap_win5: number | null;
  roll20_cap_med5: number | null;
  roll20_overheat_n: number;
  roll20_overheat_win5: number | null;
  roll20_overheat_med5: number | null;
  meta_right_label: string;
  meta_overheat_label: string;
  strategy_tone: string;
  strategy_hint: string;
}

export interface ActionBrief {
  anchor_date: string;
  position_range: string;
  position_label: string;
  position_tone: string;
  top_etfs: {
    board_id: string;
    board_name: string;
    etf_code: string;
    rhythm_code: string;
    rhythm_label: string;
    quintile: number;
    is_prime_left: boolean;
    is_prime_right?: boolean;
    win_hint: string;
  }[];
  top_stocks: {
    ts_code: string;
    name: string;
    score: number;
    quintile: number;
    board_sync_tag: string;
  }[];
  top_prime_right_stocks?: {
    ts_code: string;
    name: string;
    score: number;
    quintile: number;
    prime_right_tag: string;
    prime_right_horizons: string;
  }[];
  strategy_radar?: {
    key: string;
    title: string;
    stats: string;
    tone: string;
    total: number;
    items: { kind: "company" | "board" | "node"; id: string; name: string; sub: string }[];
  }[];
  avoid_boards: {
    board_id: string;
    board_name: string;
    level: string;
    rhythm_label: string;
  }[];
}

export interface Cockpit extends Envelope {
  anchor_date: string;
  oos_label: string;
  market_state: { state: string; trend60: number | null; as_of?: string };
  market_regime?: MarketRegime | null;
  action_brief?: ActionBrief | null;
  filters: Record<string, unknown>;
  counts: Record<string, number>;
  total: number;
  total_all: number;
  style_counts: Record<string, number>;
  executable_boards: number;
  zones: CockpitGroup[];
  rhythm_radar?: {
    capitulation_boards: CockpitBoard[];
    left_trial_boards: CockpitBoard[];
    overheat_boards: CockpitBoard[];
  };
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
  rhythm_code?: string | null;
  rhythm_label?: string | null;
  empirical_quintile?: number | null;
  is_prime_left?: boolean;
  is_prime_right?: boolean;
  prime_right_tag?: string | null;
  prime_right_horizons?: string | null;
  strategy_signals?: StrategySignal[];
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
}

export interface EmpiricalRiskFlag {
  level: string;
  tag: string;
  detail: string;
}

export interface RhythmStats {
  sample_count: number;
  win_rate_5d?: number | null;
  crash_rate_5d?: number | null;
  win_rate_20d?: number | null;
  median_ret_20d?: number | null;
  win_rate_60d?: number | null;
  median_ret_60d?: number | null;
  p10_tail_60d?: number | null;
  rr_60d?: number | null;
}

export interface LocalTemp {
  title: string;
  scope_label: string;
  temp_label: string;
  temp_tone: string;
  metrics: { label: string; value: string }[];
  resonance_badge: string;
  resonance_tone: string;
  hint: string;
}

export interface StrategyHorizon {
  h: string;
  win: string;
  med: string;
  crash?: string;
  p75?: string;
}

export interface StrategyT1Audit {
  dedup_n: number;
  raw_n: number;
  strategy_version?: string;
  cost_note: string;
  overall: string;
  equal_month_note?: string;
  regime_key: string;
  regime_label: string;
  regime_text: string;
  regime_fit: "best" | "good" | "caution" | "warn";
}

export interface StrategySignal {
  code: string;
  group: string;
  label: string;
  tone: string;
  reason: string;
  summary: string;
  horizons: StrategyHorizon[];
  t1_audit?: StrategyT1Audit | null;
  bounce_warning?: string | null;
  realtime_only?: boolean;
}

export interface StrategyShadowSummaryRow {
  strategy_code: string;
  strategy_label: string;
  kind: string;
  raw_triggers: number;
  dedup_entries: number;
  d5: { n: number; win: number | null; med: number | null };
  d20: { n: number; win: number | null; med: number | null };
  d60: { n: number; win: number | null; med: number | null };
}

export interface StrategyShadowResp extends Envelope {
  version: string;
  cooldown_days: number;
  cost_spec: Record<string, Record<string, number>>;
  start_date?: string;
  latest_date?: string;
  days: number;
  raw_total: number;
  dedup_total: number;
  by_strategy: StrategyShadowSummaryRow[];
  rows: Record<string, unknown>[];
}

export interface TechTelemetry {
  close: number | null;
  ma20: number | null;
  ma60: number | null;
  bias20: number | null;
  bias60: number | null;
  vol_ratio: number | null;
  ma60_up: boolean;
  dv_ttm: number | null;
  pb?: number | null;
  pb_cs_pct?: number | null;
  pb_pct_3y?: number | null;
  runup_2y?: number | null;
  roe: number | null;
  q_dedt_yi?: number | null;
  q_dedt_qoq?: number | null;
  q_dedt_yoy?: number | null;
  q_dedt_slope?: number | null;
  gm_qoq?: number | null;
  mf5: number | null;
  elg5: number | null;
}

export interface TopRiskSnapshot {
  trade_date: string;
  ts_code: string;
  rule_version: string;
  rule_hash: string;
  risk_level: "NONE" | "YELLOW" | "ORANGE" | "RED";
  risk_label: string;
  short_label: string;
  risk_tone: string;
  observation_tag: string;
  f1_bubble: boolean;
  f2_volume_stagnation: boolean;
  f3_industry_weakness: boolean;
  f4_pit_fundamental_weakness: boolean;
  triggers: string[];
  metrics: {
    bias120: number | null;
    valuation_odds: number | null;
    vol_ratio5: number | null;
    rel_ind_20d: number | null;
    pit_fin_bad_cnt: number;
    pit_ann_date: string;
    l2_name: string;
  };
  data_available_at: string;
  data_quality: string;
  position_guidance: string;
  stats_note: string;
}

export interface EmpiricalCardData {
  trade_date: string;
  valuation_odds: number | null;
  fundamental_accel: number | null;
  trend_structure: number | null;
  flow_resonance?: number | null;
  chain_resonance?: number | null;
  composite_score: number | null;
  quintile: number;
  quintile_label: string;
  risk_gate: string;
  risk_flag_count: number;
  risk_flags: EmpiricalRiskFlag[];
  rhythm_code?: string;
  rhythm_label?: string;
  rhythm_tone?: string;
  rhythm_hint?: string;
  rhythm_stats?: RhythmStats | null;
  market_regime?: MarketRegime | null;
  local_temp?: LocalTemp | null;
  strategy_signals?: StrategySignal[];
  tech_telemetry?: TechTelemetry | null;
  top_risk?: TopRiskSnapshot | null;
  weights: Record<string, number>;
  date_range: string[];
  sample_count: number | null;
  win_rate_20d: number | null;
  win_rate_60d: number | null;
  median_excess_20d: number | null;
  median_excess_60d: number | null;
  p75_excess_60d: number | null;
  p25_excess_60d: number | null;
  p10_tail_60d: number | null;
  empirical_rr_60d: number | null;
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
  empirical?: EmpiricalCardData | null;
  empirical_history?: EmpiricalCardData[];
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

export interface ChainNodeRow {
  trade_date: string;
  chain_id: string;
  chain_name: string;
  node_id: string;
  node_name: string;
  is_chain: boolean;
  stage: string;
  stage_label: string;
  style: string;
  summary: string;
  logic: string;
  upstream_ids: string[];
  stock_count: number;
  close: number | null;
  ret5: number | null;
  ret20: number | null;
  ret60: number | null;
  drawdown60: number | null;
  above_ma20_ratio: number | null;
  amt_share: number | null;
  pb_med: number | null;
  ep_med: number | null;
  q_pb: number | null;
  q_ep: number | null;
  q_dv: number | null;
  q_amt_share: number | null;
  spread_vs_upstream: number | null;
  transmission_note: string;
  opportunity_readiness: number;
  risk_level: number;
  zone_label: string;
  zone_subtitle: string;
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
  node_count?: number;
  nodes_brief?: { node_id: string; node_name: string; stage: string; ret20: number | null; zone_label: string }[];
  empirical_score?: number | null;
  empirical_quintile?: number | null;
  empirical_gate?: string | null;
  empirical_rr_60d?: number | null;
  win_rate_60d?: number | null;
  rhythm_code?: string | null;
  rhythm_label?: string | null;
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
}

export interface ChainsOverview extends Envelope {
  anchor_date: string;
  oos_label: string;
  market_state: { state: string; trend60: number | null; as_of?: string };
  market_regime?: MarketRegime | null;
  total_chains: number;
  total_nodes: number;
  chains: ChainNodeRow[];
  rhythm_radar?: {
    capitulation_nodes: ChainNodeRow[];
    left_trial_nodes: ChainNodeRow[];
    overheat_nodes: ChainNodeRow[];
  };
  transmission_radar?: {
    chain_id: string;
    chain_name: string;
    node_id: string;
    node_name: string;
    signal: StrategySignal;
  }[];
  highlights: {
    strengthening: ChainNodeRow[];
    starting: ChainNodeRow[];
    deep_value: ChainNodeRow[];
    crowded: ChainNodeRow[];
    transmission: ChainNodeRow[];
  };
}

export interface ChainDetailResp extends Envelope {
  anchor_date: string;
  oos_label: string;
  chain: ChainNodeRow;
  empirical?: EmpiricalCardData | null;
  empirical_history?: EmpiricalCardData[];
  stages: { stage: string; label: string; nodes: ChainNodeRow[] }[];
  edges: { from: string; from_name: string; to: string; to_name: string }[];
  trend: SeriesPoint[];
}

export interface ChainStockRow {
  trade_date: string;
  chain_id: string;
  node_id: string;
  ts_code: string;
  name: string;
  role_note: string;
  added_date: string;
  close: number | null;
  ret5: number | null;
  ret20: number | null;
  ret60: number | null;
  pb: number | null;
  pe_ttm: number | null;
  dv_ttm: number | null;
  circ_mv: number | null;
  amt20: number | null;
  above_ma20: boolean;
  empirical_score?: number | null;
  empirical_quintile?: number | null;
  empirical_gate?: string | null;
  empirical_rr_60d?: number | null;
  win_rate_60d?: number | null;
  rhythm_code?: string | null;
  rhythm_label?: string | null;
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
}

export interface CompanyAnn {
  ts_code: string;
  name?: string;
  ann_date: string;
  title: string;
  category: string;
  is_risk: boolean;
  pdf_url: string;
}

export interface ChainNodeDetailResp extends Envelope {
  anchor_date: string;
  oos_label: string;
  node: ChainNodeRow;
  empirical?: EmpiricalCardData | null;
  empirical_history?: EmpiricalCardData[];
  cockpit_history?: CockpitHistoryPoint[];
  upstream_nodes: { node_id: string; node_name: string; ret20: number | null; zone_label: string }[];
  downstream_nodes: { node_id: string; node_name: string; ret20: number | null; zone_label: string }[];
  trend: SeriesPoint[];
  stocks: ChainStockRow[];
  announcements?: CompanyAnn[];
}

export interface CompanyProfile {
  trade_date: string;
  ts_code: string;
  name: string;
  industry: string;
  list_date: string;
  close: number | null;
  ret5: number | null;
  ret20: number | null;
  ret60: number | null;
  drawdown60: number | null;
  above_ma20: boolean | null;
  pb: number | null;
  pe_ttm: number | null;
  dv_ttm: number | null;
  circ_mv: number | null;
  amt20: number | null;
  pb_pct_3y: number | null;
  pe_pct_3y: number | null;
  role_tags: string;
  risk_tags: string;
  mainbz_date: string;
  mainbz: { item: string; sales: number; share_pct: number }[];
  financials: {
    end_date: string;
    rev_yoy: number | null;
    np_yoy: number | null;
    roe: number | null;
    debt_ratio: number | null;
    ocf: number | null;
  }[];
  chain_positions: {
    chain_id: string;
    chain_name: string;
    node_id: string;
    node_name: string;
    stage: string;
    role_note: string;
    added_date: string;
  }[];
  counter_evidence: { level: string; title: string; detail: string }[];
  ann_count: number;
  risk_ann_count: number;
}

export interface CommoditySignalStats {
  n: number;
  w5: number;
  m5: number;
  c5: number;
  w20: number;
  m20: number;
  w60: number;
  m60: number;
  p75_60: number;
  w120: number;
  m120: number;
}

export interface CommoditySignalMeta {
  code: string;
  label: string;
  short_label: string;
  tone: string;
  kind: "buy" | "warn";
  rule: string;
  stats: CommoditySignalStats;
  horizon_text: string;
}

export interface CommodityPairSignal {
  code: string;
  label: string;
  short_label: string;
  tone: string;
  kind: string;
  proof: string;
  horizon_text: string;
  stats?: CommoditySignalStats;
  phys_code?: string;
  oversupply_warn?: boolean;
}

export interface CommodityStockItem {
  ts_code: string;
  stock_name: string;
  sw_l3: string;
  mainbz_product: string;
  mainbz_rev_pct: number | null;
  corr_20d: number | null;
  close: number | null;
  s_ret5: number | null;
  s_ret20: number | null;
  s_ret60: number | null;
  valuation_odds: number | null;
  composite_score?: number | null;
  rhythm_code: string | null;
  rhythm_label: string | null;
  rhythm_tone: string | null;
  risk_gate?: string | null;
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
  signals: CommodityPairSignal[];
}

export interface CommodityInventoryMethodology {
  signal_version: string;
  indicator_name: string;
  wsr_pct_1y_spec: string;
  basis_pct_spec: string;
  industry_inventory_spec: string;
  joint_states: Record<string, string>;
  audit_script: string;
  stats_artifact: string;
}

export interface CommodityItem {
  fut_code: string;
  fut_name: string;
  fut_group: string;
  unit: string;
  impact_note: string;
  commodity_order?: number;
  trade_date: string;
  px: number | null;
  ma20: number | null;
  ma60: number | null;
  above_ma20?: boolean;
  above_ma60?: boolean;
  ma20_up?: boolean;
  ret1?: number | null;
  ret5: number | null;
  ret10: number | null;
  ret20: number | null;
  ret60: number | null;
  pct_1y: number | null;
  pct_2y: number | null;
  dist_ma20?: number | null;
  ma_state: string;
  fut_signal_code: string;
  fut_signal_label: string;
  fut_signal_tone: string;
  wsr_vol?: number | null;
  wsr_unit?: string;
  wsr_pct_1y?: number | null;
  wsr_chg20?: number | null;
  wsr_cliff_20d?: boolean;
  basis_pct?: number | null;
  deliverable_inventory_state?: string;
  deliverable_inventory_label?: string;
  near_term_pricing_state?: string;
  near_term_pricing_label?: string;
  industry_inventory_state?: string;
  industry_inventory_label?: string;
  phys_code?: string;
  phys_label?: string;
  phys_tone?: string;
  phys_summary?: string;
  signal_version?: string;
  vol?: number | null;
  oi?: number | null;
  stocks?: CommodityStockItem[];
  pair_signal_codes?: string[];
}

export interface CommodityGroup {
  group: string;
  count: number;
  items: CommodityItem[];
}

export interface CommodityRadarHit {
  fut_code: string;
  fut_name: string;
  fut_group: string;
  fut_px: number | null;
  fut_unit: string;
  fut_pct_2y: number | null;
  fut_ret5: number | null;
  fut_ret10: number | null;
  fut_ret20: number | null;
  ts_code: string;
  stock_name: string;
  mainbz_product: string;
  mainbz_rev_pct: number | null;
  corr_20d: number | null;
  close: number | null;
  s_ret20: number | null;
  s_ret60: number | null;
  valuation_odds: number | null;
  rhythm_label: string | null;
  fwd5_ret?: number | null;
  fwd20_ret?: number | null;
  phys_code?: string;
  phys_label?: string;
  phys_tone?: string;
  phys_summary?: string;
  oversupply_warn?: boolean;
  proof: string;
}

export interface CommoditiesResp extends Envelope {
  anchor_date: string | null;
  replay_asof?: string | null;
  is_replay?: boolean;
  show_future?: boolean;
  oos_label?: string;
  signal_version?: string;
  inventory_methodology?: CommodityInventoryMethodology;
  total_commodities: number;
  total_links: number;
  unique_stocks?: number;
  signal_meta: Record<string, CommoditySignalMeta>;
  radar: Record<string, CommodityRadarHit[]>;
  groups: CommodityGroup[];
  commodities: CommodityItem[];
}

export interface CommoditySeriesPoint {
  trade_date: string;
  px: number | null;
  ma20: number | null;
  ma60: number | null;
  ret5: number | null;
  ret10: number | null;
  ret20: number | null;
  ret60: number | null;
  pct_2y: number | null;
  ma_state: string | null;
  fut_signal_code: string | null;
  fut_signal_label: string | null;
  fut_signal_tone: string | null;
  wsr_vol?: number | null;
  wsr_unit?: string | null;
  wsr_pct_1y?: number | null;
  wsr_chg20?: number | null;
  wsr_cliff_20d?: boolean;
  basis_pct?: number | null;
  deliverable_inventory_state?: string | null;
  deliverable_inventory_label?: string | null;
  near_term_pricing_state?: string | null;
  near_term_pricing_label?: string | null;
  industry_inventory_state?: string | null;
  industry_inventory_label?: string | null;
  phys_code?: string | null;
  phys_label?: string | null;
  phys_tone?: string | null;
  phys_summary?: string | null;
  stock_close: number | null;
  stock_close_fwd: number | null;
  stock_ret20: number | null;
  stock_valuation: number | null;
  stock_rhythm_code: string | null;
  stock_rhythm_label: string | null;
  pair_signals: { code: string; label: string; tone: string; proof: string }[];
}

export interface CommodityDetailResp extends Envelope {
  anchor_date: string;
  replay_asof?: string | null;
  is_replay?: boolean;
  show_future?: boolean;
  signal_version?: string;
  inventory_methodology?: CommodityInventoryMethodology;
  commodity: CommodityItem;
  active_stock: CommodityStockItem | null;
  stocks: CommodityStockItem[];
  series: CommoditySeriesPoint[];
  signal_meta: Record<string, CommoditySignalMeta>;
}

export interface LinkedCommodity {
  fut_code: string;
  fut_name: string;
  fut_group: string;
  unit: string;
  impact_note: string;
  mainbz_product: string;
  mainbz_rev_pct: number | null;
  corr_20d: number | null;
  trade_date: string;
  px: number | null;
  ret5: number | null;
  ret20: number | null;
  ret60: number | null;
  pct_2y: number | null;
  above_ma20: boolean;
  ma_state: string;
  fut_signal_code: string;
  fut_signal_label: string;
  fut_signal_tone: string;
  wsr_vol?: number | null;
  wsr_unit?: string;
  wsr_pct_1y?: number | null;
  basis_pct?: number | null;
  deliverable_inventory_state?: string;
  deliverable_inventory_label?: string;
  near_term_pricing_state?: string;
  near_term_pricing_label?: string;
  industry_inventory_state?: string;
  industry_inventory_label?: string;
  phys_code?: string;
  phys_label?: string;
  phys_tone?: string;
  phys_summary?: string;
  signal_version?: string;
  signals: CommodityPairSignal[];
}

export interface FundamentalDeliveryDim {
  key: string;
  title: string;
  value: number | null;
  value_text: string;
  delta_text: string;
  peer_median_text: string;
  peer_pct: number | null;
  peer_valid_n: number;
  peer_total_n: number;
  peer_missing_pct: number | null;
  status: string;
  tone: string;
  exempt: boolean;
}

export interface FundamentalDeliveryQuarter {
  end_date: string;
  ann_date: string;
  rev_yoy_pct: number | null;
  q_dedt_yi: number | null;
  q_dedt_yoy_text: string;
  grossprofit_margin: number | null;
  q_ocf_yi: number | null;
  roic: number | null;
  debt_to_assets: number | null;
}

export interface FundamentalDelivery {
  version: string;
  ts_code: string;
  as_of_date: string;
  report_end_date: string;
  ann_date: string;
  pit_note: string;
  peer_industry_l1: string;
  peer_industry_l2: string;
  peer_sample_n: number;
  company_archetype: string;
  archetype_label: string;
  archetype_focus: string;
  delivery_label: string;
  delivery_tone: string;
  dimensions: FundamentalDeliveryDim[];
  quarters: FundamentalDeliveryQuarter[];
}

export interface CompanyDetailResp extends Envelope {
  anchor_date: string;
  oos_label: string;
  in_chain_pool: boolean;
  profile: CompanyProfile;
  empirical?: EmpiricalCardData | null;
  empirical_history?: EmpiricalCardData[];
  trend: SeriesPoint[];
  announcements: CompanyAnn[];
  commodities?: LinkedCommodity[];
  fundamental_delivery?: FundamentalDelivery | null;
}

function withReplay(params?: Record<string, unknown>): Record<string, unknown> | undefined {
  if (!replayDate.value) return params;
  return {
    ...(params || {}),
    asof: replayDate.value,
    show_future: showFuture.value ? "true" : "false",
  };
}

/** [kind('s'|'b'|'c'|'n'), id, shortCode, name, pinyinInitials, sub] */
export type SearchIndexItem = [string, string, string, string, string, string];

export interface SearchIndexResp {
  items: SearchIndexItem[];
}

export const api = {
  searchIndex: () => get<SearchIndexResp>("/api/search/index"),
  status: (signal?: AbortSignal) => get<MetaStatus>("/api/meta/status", undefined, signal),
  radar: (p?: Record<string, unknown>, signal?: AbortSignal) => get<Radar>("/api/radar", p, signal),
  boards: (p: Record<string, unknown>, signal?: AbortSignal) => get<ListResponse<BoardRow>>("/api/rankings/boards", p, signal),
  etfs: (p: Record<string, unknown>, signal?: AbortSignal) => get<ListResponse<EtfRow>>("/api/rankings/etfs", p, signal),
  stocks: (p: Record<string, unknown>, signal?: AbortSignal) => get<ListResponse<StockRow>>("/api/rankings/stocks", withReplay(p), signal),
  board: (id: string, days?: number, signal?: AbortSignal) =>
    get<BoardDetail>(`/api/boards/${encodeURIComponent(id)}`, withReplay(days ? { days } : undefined), signal),
  shadow: (signal?: AbortSignal) =>
    get<{ rows: Record<string, unknown>[]; total: number; label?: string; note?: string }>("/api/shadow/ledger", undefined, signal),
  shadowStrategies: (limit = 120, signal?: AbortSignal) =>
    get<StrategyShadowResp>("/api/shadow/strategies", { limit }, signal),
  methodology: (signal?: AbortSignal) => get<Methodology>("/api/methodology", undefined, signal),
  cockpit: (p?: Record<string, unknown>, signal?: AbortSignal) => get<Cockpit>("/api/cockpit", withReplay(p), signal),
  cockpitStats: (signal?: AbortSignal) => get<CockpitStats>("/api/cockpit/stats", undefined, signal),
  chainsOverview: (p?: Record<string, unknown>, signal?: AbortSignal) =>
    get<ChainsOverview>("/api/chains/overview", withReplay(p), signal),
  chainDetail: (chainId: string, days?: number, signal?: AbortSignal) =>
    get<ChainDetailResp>(`/api/chains/${encodeURIComponent(chainId)}`, withReplay(days ? { days } : undefined), signal),
  chainNodeDetail: (chainId: string, nodeId: string, days?: number, signal?: AbortSignal) =>
    get<ChainNodeDetailResp>(
      `/api/chains/${encodeURIComponent(chainId)}/nodes/${encodeURIComponent(nodeId)}`,
      withReplay(days ? { days } : undefined),
      signal,
    ),
  companyDetail: (tsCode: string, days?: number, signal?: AbortSignal) =>
    get<CompanyDetailResp>(
      `/api/companies/${encodeURIComponent(tsCode)}`,
      withReplay(days ? { days } : undefined),
      signal,
    ),
  companyDelivery: (tsCode: string, asof?: string, signal?: AbortSignal) =>
    get<{ fundamental_delivery: FundamentalDelivery | null }>(
      `/api/companies/${encodeURIComponent(tsCode)}/delivery`,
      asof ? { asof } : withReplay(),
      signal,
    ),
  commodities: (signal?: AbortSignal) =>
    get<CommoditiesResp>("/api/commodities", withReplay(), signal),
  commodityDetail: (futCode: string, days?: number, stockCode?: string, signal?: AbortSignal) => {
    const p: Record<string, unknown> = {};
    if (days) p.days = days;
    if (stockCode) p.stock_code = stockCode;
    return get<CommodityDetailResp>(
      `/api/commodities/${encodeURIComponent(futCode)}`,
      withReplay(Object.keys(p).length ? p : undefined),
      signal,
    );
  },
};
