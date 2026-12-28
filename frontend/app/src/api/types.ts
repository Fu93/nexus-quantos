// ============================================================
// API 回應型別 — 與 app.py 各端點的回應結構一一對應
// 後端統一包裝為 { status, data, meta? }
// ============================================================

import type { z } from 'zod';
import type { ScreenInputsSchema, LocalHistorySchema, HistoricalReviewSchema, WfWindowSchema, WalkforwardSchema, UnifiedPortfolioSchema, CryptoSignalsSchema } from './schemas';

export type HistoricalReview = z.infer<typeof HistoricalReviewSchema>;
export type HistoricalDecision = HistoricalReview['decisions'][number];

export interface ApiEnvelope<T> {
  status: string;
  data: T;
  meta?: Record<string, unknown>;
}

// ── /api/overview ──
export interface OverviewData {
  regime: { regime: string };
  regime_symbol?: string | null;
  regime_date?: string | null;
  regime_sessions?: number | null;
  exposure: number | null;
  twse_close: number | null;
  twse_date?: string | null;
  twse_source?: string | null;
  // 即時報價不可用時為 null（後端不再以 0.0 假造成平盤）
  twse_change: number | null;
  twse_status?: string;
  twse_reason?: string | null;
  sma200: number | null;
  volume_billion: string;
}

// ── /api/schedules ──
export interface ScheduleItem {
  task: string;
  label: string;
  next_run: string | null;   // 機器本地時間（Europe/London）
  last_run: string | null;
  last_result: number | null;
  state: string;
}

// ── /api/terminal/chart/{code}?format=meta ──
export interface ChartMetaResponse {
  data_date?: string | null;
  bars?: number | null;
  comparison?: {
    start: string; end: string; observations: number;
    stock_pct: number; taiex_pct: number; excess_pp: number;
  } | null;
  status: string;
  available: boolean;
  code: string;
  days: number;
  dark: boolean;
  width?: number | null;
  height?: number | null;
  generation?: string | null;
  png_filename?: string | null;
  png_size_bytes?: number | null;
  html_available?: boolean | null;
  html_size_bytes?: number | null;
  generated_at?: string | null;
  png_url?: string | null;
  html_url?: string | null;
  reason?: string | null;
}

// ── MACD 規格策略候選 ──
export interface MACDCandidate {
  symbol: string;
  code: string;
  as_of_date: string;
  key_date: string;
  volume_ratio: number;
  name?: string;
  current_close: number;
  entry_trigger: number;
  key_high: number;
  key_low: number;
  stop_price: number;
  atr: number;
  key_atr: number;
  active_strategies: string[];
  symbol_status: 'SIGNAL_PENDING' | 'LONG';
  age: number;
  max_age: number;
  tp1_1_5r?: number;
  tp2_2_5r?: number;
  invalidation_condition?: string;
  macd?: number;
  signal?: number;
  histogram?: number;
  ema50?: number;
  confirmation_hint?: string;
}

// ── /api/signals ──
export interface SignalDetails {
  close?: number;
  ml_enhanced?: boolean;
  /** null = 卡片沒有技術面維度（未知），不是 0 分 */
  tech_score?: number | null;
  supertrend_dir?: number | null;
  /** fail-closed 卡片會帶 ON-HOLD 等字樣 */
  plan_status?: string | null;
  macd_strategy?: Partial<MACDCandidate>;
}

export interface Signal {
  stock_id: string;
  stock_name?: string | null;
  as_of_date?: string | null;
  score_basis?: string | null;
  avg_turnover?: number | null;
  turnover_basis?: string | null;
  confidence?: number;
  confidence_effective?: number;
  /** 權威方向欄位：'LONG' | 'SHORT' | 'NEUTRAL' | null */
  direction?: string | null;
  /** 生產掃描器語義：+1 = 短線多、-1 = 短線空、0 = 中立、null = 未知 */
  short?: number | null;
  /** null = 卡片沒有該維度／分數不是數值 */
  valuation_position?: string | null;
  signal_details?: SignalDetails;
  tech_reason?: string;
  /** null = 卡片沒有基本面維度（舊碼曾以 alpha 分數冒充） */
  fund_score?: number | null;
  score?: number;
  plan_status?: string | null;
}

export interface SignalsMeta {
  source?: string;
  scan_date?: string | null;
  is_stale?: boolean;
  /** 即時掃描逾時（與「真的沒有訊號」區分） */
  timed_out?: boolean;
  /** 即時掃描 worker 失敗（與「真的沒有訊號」區分） */
  scan_failed?: boolean;
  scan_skipped?: boolean;
  has_screen?: boolean;
  /** 後端回報的失敗原因（人可讀） */
  reason?: string | null;
  /** 原始例外字串（供診斷） */
  error?: string | null;
  live_timeout?: boolean;
}

// ── /api/health ──
export interface PytestInfo {
  ok: boolean | null;
  reason?: string | null;
  running: boolean;
  detail?: string;
  passed: number;
  failed: number;
  total: number;
  last_run: string | null;
}

export interface DataHealthDomain {
  domain: string;
  status: string;
  latest?: string | null;
  expected?: string | null;
  error?: string | null;
  coverage?: { latest_rows?: number | null; universe?: number | null; pct?: number | null } | null;
}

export interface DataHealthComponent {
  source?: string | null;
  status?: string | null;
  ok?: boolean | null;
  degraded?: boolean | null;
  reported_status?: string | null;
  generated_at?: string | null;
  target_date?: string | null;
  expected_tw_date?: string | null;
  reason?: string | null;
  degraded_domains?: string[] | null;
  domains?: DataHealthDomain[] | null;
  universe?: string | null;
  universe_size?: number | null;
  required_filing_month?: string | null;
  local_coverage_status?: string | null;
  missing_roe_codes?: string[] | null;
  missing_fscore_codes?: string[] | null;
  coverage_pct?: number | null;
  roe_covered?: number | null;
  fscore_covered?: number | null;
  both_covered?: number | null;
  missing_both?: number | null;
  missing_roe?: number | null;
  missing_fscore?: number | null;
}

export interface SnapshotMode {
  is_demo?: boolean | null;
  scan_date?: string | null;
  run_id?: string | null;
  mode?: string | null;
  as_of_date?: string | null;
  live_expected_tw_date?: string | null;
  source?: string | null;
  note?: string | null;
}

export interface DataHealth {
  status?: string | null;
  ok?: boolean | null;
  degraded?: boolean | null;
  stale?: boolean | null;
  expected_tw_date?: string | null;
  generated_at?: string | null;
  reasons?: string[] | null;
  snapshot_mode?: SnapshotMode | null;
  daily_chain?: DataHealthComponent | null;
  fundamentals?: DataHealthComponent | null;
}

export interface MlModelProvenance {
  meta_present?: boolean | null;
  meta_path?: string | null;
  cv_method?: string | null;
  train_start?: string | null;
  train_end?: string | null;
  trained_at_utc?: string | null;
  n_samples?: number | null;
  oos_rank_ic_mean?: number | null;
  oos_rank_ic_std?: number | null;
  feature_schema_count?: number | null;
  model_sha256?: string | null;
  integrity_ok?: boolean | null;
  age_days?: number | null;
  stale_warning?: boolean | null;
  warning?: string | null;
}

export type ScreenInputs = z.infer<typeof ScreenInputsSchema>;
export type LocalHistory = z.infer<typeof LocalHistorySchema>;

export interface HealthData {
  local_history?: LocalHistory | null;
  status?: string | null;
  offline?: boolean | null;
  data_health_status?: string | null;
  data_health?: DataHealth | null;
  price_cache_time: string;
  price_cache_count: number;
  ml_model_status: string;
  ml_model_available?: boolean | null;
  ml_model_provenance?: MlModelProvenance | null;
  db_status: string;
  pipeline_last_run: string;
  pipeline_status: string;
  pipeline_regime: string;
  pipeline_universe_size: number | null;
  pipeline_signal_count: number | null;
  finmind_status?: string | null;
  pytest: PytestInfo;
}

// ── /api/performance ──
export interface EquityPoint {
  open_positions?: number | null;
  cash?: number | null;
  market_value?: number | null;
  total_equity?: number | null;
  benchmark_close?: number | null;
  date: string;
  benchmark: number;
  strategy: number | null;
}

export interface PerfMetrics {
  total_return?: number | null;
  trade_count?: number;
  note?: string;
}

export interface PerformanceData {
  review?: HistoricalReview;
  basis?: 'backtest_mtm' | 'portfolio_mtm' | 'benchmark_only';
  benchmark_valid?: boolean;
  run_id?: string | null;
  equity_curve: EquityPoint[];
  metrics: PerfMetrics;
}

// ── /api/execution ──
export interface ExecutionRecord {
  fixed_slippage_twd?: number | null;
  impact_ticks_twd?: number | null;
  commission_twd?: number | null;
  tax_twd?: number | null;
  gap_haircut_twd?: number | null;

  costs?: number | null;
  signal_date?: string | null;
  quantity?: number | null;
  pnl_net?: number | null;
  run_id?: string | null;
  stock_id: string;
  date: string;
  exit_date?: string | null;
  direction?: number; // 1=多頭, -1=放空
  period?: string; // long | mid | short
  price: number | null;
  exec_price: number | null;
  status?: string | null;
  pnl_status?: string | null;
  pnl_reason?: string | null;
  mark_date?: string | null;
  pnl_pct?: number | null;
  slip_pct: string;
  slip_type: string;
  reason: string;
}

// ── /api/exec_stats ──
export interface ExecStatsData {
  sys_slippage_pct: number | null;
  round_trip_cost_pct: number | null;
  avg_slip: string | null;
  avg_gross_return_pct?: number | null;
  trade_count: number;
  completed_trade_count: number;
}

// ── /api/pipeline_runs ──
export interface PipelineRun {
  run_date?: string;
  run_id?: string;
  status: string;
  regime: string;
  universe_size: number;
  signal_count: number;
}

// ── /api/walkforward ──
export type WfWindow = z.infer<typeof WfWindowSchema>;
export type WalkforwardData = z.infer<typeof WalkforwardSchema>;

// ── /api/factors ──
export interface FeatureImportance {
  feature_name: string;
  importance_pct: number;
}

export interface DecayMonitor {
  /** null = 未評估（後端 status=INSUFFICIENT），不是「未觸發」。 */
  is_triggered: boolean | null;
  status?: string | null;
  sample_size?: number | null;
  win_rate: number | null;
  sharpe: number | null;
  reason: string;
}

export interface FactorIC {
  factor_name: string;
  ic: number | null;
  ir: number | null;
  half_life: number | null;
  status: string;
  detail?: string;
}

export interface FactorsData {
  feature_importance_note?: string;
  feature_importance?: FeatureImportance[];
  decay_monitor?: DecayMonitor;
  factor_ic_note?: string;
  factor_ic?: FactorIC[];
}

// ── /api/strategy_health ──
export interface RollingPoint {
  date: string;
  win_rate_20t: number;
  sharpe_20t: number | null;
  equity: number | null;
}

export interface StratHealthData {
  has_closed_data: boolean;
  closed_trade_count: number;
  /** 後端未評估（例如零筆平倉）時為 null，不得由前端補成正常值。 */
  score?: number | null;
  level?: string | null;
  win_rate_short?: number | null;
  win_rate_long?: number | null;
  position_size_factor?: number | null;
  can_open_new?: boolean | null;
  drawdown_pct?: number | null;
  drawdown_state?: string | null;
  avg_pnl_short?: number | null;
  profit_factor?: number | null;
  consecutive_losses?: number | null;
  reasons?: string[];
  rolling_history?: RollingPoint[];
  daily_equity?: { date: string; total_equity: number }[];
}

// ── /api/factor_exposure ──
export interface FactorExposureRow {
  date: string;
  fundamental_score?: number | null;
  pe_percentile?: number | null;
  pb_percentile?: number | null;
  rev_yoy?: number | null;
  rsi?: number | null;
  adx?: number | null;
  rs_20d?: number | null;
  rs_60d?: number | null;
}

// ── /api/realtime_market ──
export interface RealtimeMarketData {
  index: number | null;
  change_pct: number | null;
  volume_100m: number | null;
  quote_date?: string | null;
  stale?: boolean;
}

// ── /api/task/status ──
export interface TaskProgress {
  pct?: number | null;
  stage?: string;
}

export interface TaskStatusData {
  running: boolean;
  task_label?: string;
  elapsed_sec?: number;
  remaining_sec?: number;
  expected_sec?: number;
  hard_timeout_sec?: number;
  progress?: TaskProgress;
}

// ── POST /api/trigger/* ──
export interface TriggerResponse {
  status: string;
  message: string;
}

// ── GET /api/portfolio/unified ──
export type UnifiedPortfolioResponse = z.infer<typeof UnifiedPortfolioSchema>;
export type UnifiedPortfolioStudy = Extract<UnifiedPortfolioResponse, {status: 'success'}>;
export type UnifiedPortfolioAllocation = UnifiedPortfolioStudy['allocations'][number];
export type UnifiedPortfolioSummary = UnifiedPortfolioStudy['summary'];

// ── GET /api/crypto/signals ──
export type CryptoSignalsResponse = z.infer<typeof CryptoSignalsSchema>;
export type CryptoSignalItem = Extract<CryptoSignalsResponse, {status: 'success'}>['signals'][number];

// ── v1.2.0 Global MarketSpec, OMS Audit Journal & HRP Portfolio Optimizer ──
export interface MarketSpecItem {
  code: string;
  name: string;
  currency: string;
  lot_size?: number | null;
  commission_rate?: number | null;
  min_commission?: number | null;
  buy_tax_rate?: number | null;
  sell_tax_rate?: number | null;
  etf_sell_tax_rate?: number | null;
  day_trade_sell_tax_rate?: number | null;
  ptm_levy_threshold?: number | null;
  ptm_levy_amount?: number | null;
  finra_taf_per_share?: number | null;
  settlement_days?: number | null;
}

export interface FrictionQuoteData {
  impact_assumptions?: { adv_shares: number; daily_vol: number } | null;
  market: string;
  currency: string;
  notional: number;
  commission: number;
  tax: number;
  levy: number;
  total_statutory_cost: number;
  statutory_bps: number;
  tick_size: number;
  snapped_price: number;
  slippage?: number | null;
  total_friction?: number | null;
  friction_bps?: number | null;
}

export interface OmsAuditEvent {
  seq: number;
  timestamp_utc: string;
  event_type: string;
  order_id: string;
  symbol: string;
  action: string;
  quantity: number;
  price: number;
  cash_after: number;
  realized_pnl_after: number;
  deficit_after?: number | null;
  reason?: string | null;
  prev_hash?: string | null;
  entry_hash?: string | null;
}

export interface OmsAuditJournalData {
  chain_valid: boolean;
  verdict: string;
  total_events: number;
  retained_events?: number | null;
  fills?: number | null;
  rejections?: number | null;
  cancellations?: number | null;
  forced_liquidations?: number | null;
  persisted?: boolean | null;
  head_hash?: string | null;
  recent_events?: OmsAuditEvent[] | null;
}

export interface HrpComparisonData {
  solver?: string | null;
  linkage?: string | null;
  ordered_symbols?: string[] | null;
  weights: Record<string, number>;
  cash_weight?: number | null;
  annual_volatility_pct?: number | null;
  diversification_ratio?: number | null;
  herfindahl_index?: number | null;
  effective_n?: number | null;
}

export interface PortfolioOptimizeResponse {
  herfindahl_index?: number | null;
  effective_n?: number | null;
  sample_start?: string | null;
  sample_end?: string | null;
  overlapping_bars?: number | null;
  status: string;
  objective: string;
  solver?: string | null;
  weights: Record<string, number>;
  cash_weight?: number | null;
  expected_annual_return_pct?: number | null;
  annual_volatility_pct?: number | null;
  sharpe_ratio?: number | null;
  sector_map?: Record<string, string> | null;
  sector_allocations?: Record<string, number> | null;
  max_sector_weight_limit?: number | null;
  max_single_weight_limit?: number | null;
  hrp_comparison?: HrpComparisonData | null;
  diagnostics?: string[] | null;
}
