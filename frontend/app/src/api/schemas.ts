// ============================================================
// API 回應 Zod Schemas — 執行期型別安全驗證
// ------------------------------------------------------------
// 目的：取代「`as T` 直接斷言」的反模式，讓每個端點的回應在
// 進入 UI 前先經 Zod 執行期驗證（schema 契約），捕捉前後端
// 結構漂移，讓「TypeScript 型別」不再只是一廂情願。
//
// 設計原則（不破壞既有畫面）：
// - 容器結構（物件 / 陣列）是驗證重點，確保骨架正確。
// - 內層純量一律 .nullish()（可缺省或 null）＋ .optional()，
//   容忍後端缺欄 / 給 null，避免「過度嚴格」把原本能顯示的
//   資料整批判空。偵測的是「型別/結構錯位」，而非做客製修剪。
// - 這是唯一來源；如有需要可用 z.infer<> 取推導型別。
// ============================================================
import { z } from 'zod';

// ── 可選純量（缺省或 null 皆可）─────────────────────────────
const N = z.number().nullish(); // 可選數值
const S = z.string().nullish(); // 可選字串
const B = z.boolean().nullish(); // 可選布林
// 可為數字或字串（後端有時以 "---" 等文字代表「待成交/無價」）
const NumOrStr = z.union([z.number(), z.string()]).nullish();

// ── /api/overview ──
export const OverviewSchema = z.object({
  regime: z.object({ regime: z.string().nullish() }).nullish(),
  regime_symbol: S,
  regime_date: S,
  regime_sessions: N,
  exposure: N,
  twse_close: N,
  twse_source: S,
  twse_date: S,
  twse_change: N,
  twse_status: S,
  twse_reason: S,
  sma200: N,
  volume_billion: S,
}).nullish();

// ── /api/schedules ──
export const ScheduleSchema = z.object({
  task: z.string(),
  label: z.string(),
  next_run: S,
  last_run: S,
  last_result: N,
  state: S,
}).array().nullish();

// ── /api/terminal/chart/{code}?format=meta ──
export const ChartMetaSchema = z.object({
  generation: z.string().regex(/^[a-f0-9]{32}$/).nullish(),
  data_date: S,
  bars: N,
  comparison: z.object({
    start: z.string(), end: z.string(), observations: z.number(),
    stock_pct: z.number(), taiex_pct: z.number(), excess_pp: z.number(),
  }).nullish(),
  status: z.string(),
  available: z.boolean(),
  code: z.string(),
  days: z.number(),
  dark: z.boolean(),
  width: N,
  height: N,
  png_filename: S,
  png_size_bytes: N,
  html_available: B,
  html_size_bytes: N,
  generated_at: S,
  png_url: S,
  html_url: S,
  reason: S,
});
export const SignalSchema = z.object({
  stock_id: z.string(),
  stock_name: S,
  as_of_date: S,
  score_basis: S,
  avg_turnover: N,
  turnover_basis: S,
  confidence: N,
  confidence_effective: N,
  direction: S,      // 權威方向：'LONG' | 'SHORT' | 'NEUTRAL' | null
  short: N,          // 生產掃描器語義：+1 = 多, -1 = 空, 0 = 中立, null = 未知
  valuation_position: S,
  signal_details: z.object({
    close: N,
    ml_enhanced: B,
    tech_score: N,
    supertrend_dir: N,
    plan_status: S,
  }).nullish(),
  tech_reason: S,
  fund_score: N,
  score: N,
  plan_status: S,
});

export const MACDCandidateSchema = z.object({
  symbol: z.string(),
  code: z.string().regex(/^[0-9][A-Z0-9]{3,7}$/),
  as_of_date: z.iso.date(),
  key_date: z.iso.date(),
  volume_ratio: z.number().positive(),
  name: S,
  current_close: z.number().positive(),
  entry_trigger: z.number().positive(),
  key_high: z.number().positive(),
  key_low: z.number().positive(),
  stop_price: z.number().positive(),
  atr: z.number().positive(),
  key_atr: z.number().positive(),
  active_strategies: z.array(z.string().trim().min(1)).min(1),
  symbol_status: z.enum(['SIGNAL_PENDING', 'LONG']),
  age: z.number().int().nonnegative(),
  max_age: z.literal(5),
  tp1_1_5r: N,
  tp2_2_5r: N,
  invalidation_condition: S,
  macd: N,
  signal: N,
  histogram: N,
  ema50: N,
  confirmation_hint: S,
}).refine((row) => (
  row.key_date <= row.as_of_date && (row.age === 0) === (row.key_date === row.as_of_date) && row.age <= row.max_age &&
  Math.abs(row.key_low - row.key_atr - row.stop_price) <= 0.010001 &&
  row.key_low <= row.key_high && row.stop_price < row.key_low && row.key_high === row.entry_trigger &&
  (row.symbol_status === 'LONG'
    ? row.age > 0 && row.current_close > row.key_high && row.volume_ratio >= 1.2
    : row.age < row.max_age && row.current_close <= row.key_high && row.current_close >= row.key_low)
));

export const MACDCoverageSchema = z.object({
  as_of_date: z.iso.date(),
  is_stale: z.literal(false),
  scanned_universe: z.number().int().positive(),
  completed_symbols: z.number().int().positive(),
  available_universe: z.number().int().positive().optional(),
  total_pending: z.number().int().nonnegative(),
  total_confirmed: z.number().int().nonnegative(),
}).refine(meta => (
  meta.scanned_universe >= meta.completed_symbols &&
  (meta.available_universe === undefined || meta.available_universe >= meta.scanned_universe) &&
  meta.total_pending + meta.total_confirmed <= meta.completed_symbols
));

export const SignalsMetaSchema = z.object({
  source: S,
  scan_date: S,
  is_stale: B,
  timed_out: B,
  scan_failed: B,
  scan_skipped: B,
  has_screen: B,
  reason: S,
  error: S,
  live_timeout: B,
}).nullish();

// ── /api/health ──
export const PytestInfoSchema = z.object({
  ok: B,
  reason: S,
  running: B,
  detail: S,
  passed: N,
  failed: N,
  total: N,
  last_run: S,
});

const DataHealthDomainSchema = z.object({
  domain: z.string(),
  status: z.string(),
  latest: S,
  expected: S,
  error: S,
  coverage: z.object({
    latest_rows: N,
    universe: N,
    pct: N,
  }).nullish(),
});

const DataHealthComponentSchema = z.object({
  source: S,
  status: S,
  ok: B,
  degraded: B,
  reported_status: S,
  generated_at: S,
  target_date: S,
  expected_tw_date: S,
  reason: S,
  degraded_domains: z.array(z.string()).nullish(),
  domains: z.array(DataHealthDomainSchema).nullish(),
  universe: S,
  universe_size: N,
  required_filing_month: S,
  local_coverage_status: S,
  missing_roe_codes: z.array(z.string().regex(/^[1-9][0-9]{3}$/)).max(12).nullish(),
  missing_fscore_codes: z.array(z.string().regex(/^[1-9][0-9]{3}$/)).max(12).nullish(),
  coverage_pct: N,
  roe_covered: N,
  fscore_covered: N,
  both_covered: N,
  missing_both: N,
  missing_roe: N,
  missing_fscore: N,
});

const SnapshotModeSchema = z.object({
  is_demo: B,
  scan_date: S,
  run_id: S,
  mode: S,
  as_of_date: S,
  live_expected_tw_date: S,
  source: S,
  note: S,
}).nullish();

export const DataHealthSchema = z.object({
  status: S,
  ok: B,
  degraded: B,
  stale: B,
  expected_tw_date: S,
  generated_at: S,
  reasons: z.array(z.string()).nullish(),
  snapshot_mode: SnapshotModeSchema,
  daily_chain: DataHealthComponentSchema.nullish(),
  fundamentals: DataHealthComponentSchema.nullish(),
}).nullish();

export const MlProvenanceSchema = z.object({
  meta_present: B,
  meta_path: S,
  cv_method: S,
  train_start: S,
  train_end: S,
  trained_at_utc: S,
  n_samples: N,
  oos_rank_ic_mean: N,
  oos_rank_ic_std: N,
  feature_schema_count: N,
  model_sha256: S,
  integrity_ok: B,
  age_days: N,
  stale_warning: B,
  warning: S,
}).passthrough().nullish();

export const ScreenInputsSchema = z.object({
  as_of: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  eps_period: z.string().regex(/^\d{4}Q[1-4]$/),
  items: z.array(z.object({
    code: z.string().regex(/^[1-8][0-9]{3}$/),
    sessions: z.number().int().nonnegative(),
    last: z.string().nullable(),
    required: z.object({ history: z.boolean(), quote: z.boolean(), match: z.boolean(), eps: z.boolean() }),
    optional: z.object({ index: z.boolean(), revenue: z.boolean(), flow: z.boolean() }),
    risk: z.object({ benchmark: z.boolean(), regulatory: z.boolean() }),
    research: z.object({
      quarter: z.object({
        roe: z.number().finite(),
        checks: z.number().int().min(0).max(9),
      }).nullable(),
      industry: z.object({
        above: z.number().int().nonnegative(),
        total: z.number().int().min(2),
      }).refine(value => value.above <= value.total).nullable(),
    }).optional(),
    ready: z.boolean(),
    complete: z.boolean(),
  })).length(1),
});

export const LocalHistorySchema = z.object({
  source: z.literal('MARKET_REPORTS').optional(),
  checked: z.number().int().min(0),
  rejected: z.number().int().min(0),
  partial: z.boolean(),
  items: z.array(z.object({
    code: z.string().regex(/^\d{4,6}[A-Z]?$/),
    name: z.string(),
    market: z.enum(['TWSE', 'TPEx']),
    sessions: z.number().int().positive(),
    as_of: z.string(),
    first: z.string(),
    closes: z.array(z.number().finite().positive()).min(1).max(24),
  })).max(4),
});

export const HealthSchema = z.object({
  local_history: LocalHistorySchema.nullish().catch(null),
  status: S,
  offline: B,
  data_health_status: S,
  data_health: DataHealthSchema,
  price_cache_time: S,
  price_cache_count: N,
  ml_model_status: S,
  ml_model_available: B,
  ml_model_provenance: MlProvenanceSchema,
  db_status: S,
  pipeline_last_run: S,
  pipeline_status: S,
  pipeline_regime: S,
  pipeline_universe_size: N,
  pipeline_signal_count: N,
  finmind_status: S,
  pytest: PytestInfoSchema.nullish(),
}).nullish();

// ── /api/performance ──
export const EquityPointSchema = z.object({
  open_positions: N,
  total_equity: N,
  cash: N,
  market_value: N,
  benchmark_close: N,
  date: z.string(),
  benchmark: N,
  strategy: N,
  benchmark_return: N,
  strategy_return: N,
}).transform((val) => ({
  ...val,
  benchmark: val.benchmark ?? val.benchmark_return ?? null,
  strategy: val.strategy ?? val.strategy_return ?? null,
  benchmark_return: val.benchmark_return ?? val.benchmark ?? null,
  strategy_return: val.strategy_return ?? val.strategy ?? null,
}));

export const PerfMetricsSchema = z.object({
  total_return: N,
  trade_count: N,
  note: S,
}).nullish();

export const HistoricalReviewSchema = z.object({
  universe_size: z.number().int().positive(),
  net_pnl: z.number(),
  costs: z.number().nonnegative(),
  decisions: z.array(z.object({
    signal_date: z.string(), stock_id: z.string(), name: z.string(), direction: z.number(),
    period: z.string(), close: z.number().positive(), regime: z.string(), reason: z.string(),
    entry_date: z.string().nullable(), breaker_active: z.union([z.literal(0), z.literal(1)]),
    sample_end: z.string().nullish(), paused_since: z.string().nullish(),
    sample_size: z.number().nullable(), win_rate: z.number().nullable(), trade_sharpe: z.number().nullable(),
  })),
  sessions: z.array(z.object({
    date: z.string(), scanned_symbols: z.number().nullable(), candidates: z.number().nullable(),
    risk_blocked: z.number().nullable(), borrow_blocked: z.number().nullable(), duplicates: z.number().nullable(),
    entries: z.number(), exits: z.number(),
    open_positions: z.number(), cash: z.number(), market_value: z.number(), total_equity: z.number(),
  })).min(1),
});

export const PerformanceSchema = z.object({
  review: HistoricalReviewSchema.optional(),
  basis: z.enum(['backtest_mtm', 'portfolio_mtm', 'benchmark_only']).optional(),
  run_id: S,
  benchmark_valid: B,
  equity_curve: z.array(EquityPointSchema).nullish(),
  metrics: PerfMetricsSchema,
}).nullish();

// ── /api/execution ──
export const ExecutionRecordSchema = z.object({
  fixed_slippage_twd: N,
  impact_ticks_twd: N,
  commission_twd: N,
  tax_twd: N,
  gap_haircut_twd: N,

  signal_date: S,
  costs: N,
  quantity: N,
  pnl_net: N,
  run_id: S,
  stock_id: z.string(),
  date: z.string(),
  exit_date: S,
  direction: N,
  period: S,
  price: NumOrStr,
  exec_price: NumOrStr,
  entry_price: NumOrStr,
  exit_price: NumOrStr,
  pnl_status: S,
  pnl_reason: S,
  mark_date: S,
  slip_pct: S,
  slip_type: S,
  reason: S,
  pnl_pct: N,
  status: S,
}).transform((val) => ({
  stock_id: val.stock_id,
  signal_date: val.signal_date,
  costs: val.costs,
  fixed_slippage_twd: val.fixed_slippage_twd,
  impact_ticks_twd: val.impact_ticks_twd,
  commission_twd: val.commission_twd,
  tax_twd: val.tax_twd,
  gap_haircut_twd: val.gap_haircut_twd,

  quantity: val.quantity,
  pnl_net: val.pnl_net,
  run_id: val.run_id,
  date: val.date,
  exit_date: val.exit_date ?? null,
  direction: val.direction ?? undefined,
  period: val.period ?? undefined,
  status: val.status,
  pnl_pct: val.pnl_pct,
  pnl_status: val.pnl_status,
  pnl_reason: val.pnl_reason,
  mark_date: val.mark_date,
  price: val.price ?? val.entry_price ?? null,
  exec_price: val.exec_price ?? val.exit_price ?? null,
  slip_pct: val.slip_pct ?? (val.pnl_pct != null ? `${val.pnl_pct > 0 ? '+' : ''}${val.pnl_pct}%` : '—'),
  slip_type: val.slip_type ?? (val.pnl_pct != null ? (val.pnl_pct > 0 ? 'gain' : val.pnl_pct < 0 ? 'loss' : 'neutral') : 'pending'),
  reason: val.reason ?? '',
}));

// ── /api/exec_stats ──
export const ExecStatsSchema = z.object({
  sys_slippage_pct: N,
  round_trip_cost_pct: N,
  avg_slip: S,
  avg_gross_return_pct: N,
  trade_count: N,
  completed_trade_count: N,
}).nullish();

// ── /api/pipeline_runs ──
export const PipelineRunSchema = z.object({
  run_date: S,
  run_id: S,
  status: z.string(),
  regime: z.string().nullish(),
  universe_size: N,
  signal_count: N,
});

// ── /api/walkforward ──
export const WfWindowSchema = z.object({
  window_id: z.number().int().nonnegative(),
  is_period: z.string(),
  oos_period: z.string(),
  is_return: z.number().nullable(),
  oos_return: z.number(),
  is_trades: z.number().int().nonnegative(),
  oos_trades: z.number().int().nonnegative(),
  best_stop_mult: z.number().positive().nullable(),
  best_max_hold: z.number().int().positive().nullable(),
  overfit_ratio: z.number().nullable(),
  status: z.enum(['OK', 'OVERFIT', 'NO_FIT', 'FLAT', 'NONPOSITIVE_IS']),
});

export const WalkforwardSchema = z.object({
  train_days: z.number().int().positive(),
  test_days: z.number().int().positive(),
  step_days: z.number().int().positive(),
  cash_windows: z.number().int().nonnegative(),
  comparable_windows: z.number().int().nonnegative(),
  unused_sessions: z.number().int().nonnegative(),
  oos_avg_return: z.number().nullable(),
  oos_positive_ratio: z.number().min(0).max(1).nullable(),
  avg_overfit_ratio: z.number().nullable(),
  is_overfitted: z.boolean().nullable(),
  consistency_score: z.number().min(0).max(100).nullable(),
  recommendation: z.string(),
  windows: z.array(WfWindowSchema),
  reason: S,
});

// ── /api/factors ──
export const FeatureImportanceSchema = z.object({
  feature_name: z.string(),
  importance_pct: N,
});

export const DecayMonitorSchema = z.object({
  // is_triggered 為 null 代表「未評估」（後端 status=INSUFFICIENT），
  // 不得在前端解讀成 false（未觸發）而畫成綠燈。
  is_triggered: B,
  status: S,
  sample_size: N,
  win_rate: N,
  sharpe: N,
  reason: S,
});

export const FactorICSchema = z.object({
  factor_name: z.string(),
  ic: N,
  ir: N,
  half_life: N,
  status: z.string().nullish(),
  detail: S,
});

export const FactorsSchema = z.object({
  feature_importance_note: S,
  feature_importance: z.array(FeatureImportanceSchema).nullish(),
  decay_monitor: DecayMonitorSchema.nullish(),
  factor_ic_note: S,
  factor_ic: z.array(FactorICSchema).nullish(),
}).nullish();

// ── /api/strategy_health ──
export const RollingPointSchema = z.object({
  date: z.string(),
  win_rate_20t: N,
  sharpe_20t: N,
  equity: N,
});

export const StratHealthSchema = z.object({
  daily_equity: z.array(z.object({ date: z.string(), total_equity: z.number().positive() })).nullish(),
  has_closed_data: B,
  closed_trade_count: N,
  score: N,
  level: S,
  win_rate_short: N,
  win_rate_long: N,
  position_size_factor: N,
  can_open_new: B,
  drawdown_pct: N,
  drawdown_state: S,
  avg_pnl_short: N,
  profit_factor: N,
  consecutive_losses: N,
  reasons: z.array(z.string()).nullish(),
  rolling_history: z.array(RollingPointSchema).nullish(),
  // 支援後端原生嵌套格式
  health_score: N,
  status: S,
  sizing_multiplier: N,
  closed_trades_count: N,
  metrics: z.object({
    win_rate_short: N,
    win_rate_long: N,
    profit_factor_short: N,
    avg_pnl_short: N,
    consecutive_losses: N,
    high_conf_hit_rate: N,
  }).nullish(),
  warnings: z.array(z.string()).nullish(),
}).transform((val) => {
  const m = val.metrics || {};
  const closedCount = val.closed_trade_count ?? val.closed_trades_count;
  const factor = val.position_size_factor ?? val.sizing_multiplier;
  // 2026-10-21 (P8 假成功)：這裡原本把缺值補成 100 / HEALTHY / NORMAL / 1.0 / 可開新倉。
  // 那等於「後端沒評估」時由前端捏造一顆綠燈。缺值一律保留 null，
  // 由畫面顯示「未評估」，不得產生看起來正常的數字。
  return {
    has_closed_data: val.has_closed_data ?? (closedCount ?? 0) > 0,
    closed_trade_count: closedCount ?? 0,
    score: val.score ?? val.health_score ?? null,
    level: val.level ?? val.status ?? null,
    win_rate_short: val.win_rate_short ?? m.win_rate_short ?? null,
    win_rate_long: val.win_rate_long ?? m.win_rate_long ?? null,
    position_size_factor: factor ?? null,
    can_open_new: val.can_open_new ?? null,
    drawdown_pct: val.drawdown_pct ?? null,
    drawdown_state: val.drawdown_state ?? null,
    avg_pnl_short: val.avg_pnl_short ?? m.avg_pnl_short ?? null,
    profit_factor: val.profit_factor ?? m.profit_factor_short ?? null,
    consecutive_losses: val.consecutive_losses ?? m.consecutive_losses ?? null,
    reasons: val.reasons ?? val.warnings ?? [],
    rolling_history: val.rolling_history ?? [],
    daily_equity: val.daily_equity ?? [],
  };
}).nullish();

// ── /api/factor_exposure ──
export const FactorExposureRowSchema = z.object({
  date: z.string(),
  fundamental_score: N,
  pe_percentile: N,
  pb_percentile: N,
  rev_yoy: N,
  rsi: N,
  adx: N,
  rs_20d: N,
  rs_60d: N,
});

// ── /api/realtime_market ──
export const RealtimeMarketSchema = z.object({
  index: N,
  change_pct: N,
  volume_100m: N,
  quote_date: S,
  stale: B,
}).nullish();

// ── /api/task/status ──
export const TaskProgressSchema = z.object({
  pct: N,
  stage: S,
}).nullish();

export const TaskStatusSchema = z.object({
  running: z.boolean(),
  task_label: S,
  elapsed_sec: N,
  remaining_sec: N,
  expected_sec: N,
  hard_timeout_sec: N,
  progress: TaskProgressSchema,
}).nullish();

// ── POST /api/trigger/* ──
export const TriggerResponseSchema = z.object({
  status: z.string(),
  message: z.string(),
}).nullish();

// ── GET /api/portfolio/unified ──
const tradingDay = z.string().regex(/^\d{4}-\d{2}-\d{2}$/);
const weightPct = z.number().min(0).max(100.000001);
const assetRisk = z.object({
  asset_id: z.string(), code: z.string(), name: z.string(),
  asset_class: z.enum(['TW_EQUITY','CRYPTO_PERP']), side: z.enum(['LONG','SHORT']),
  close_price: z.number().positive().nullable(), sleeve_nav_twd: z.number().positive().optional(),
  score: N, volatility_pct: z.number().positive(), variance_share_pct: z.number(), weight_pct: weightPct,
}).refine(a => a.asset_class === 'TW_EQUITY'
  ? a.side === 'LONG' && a.close_price != null && a.asset_id === `TW:${a.code}`
  : a.sleeve_nav_twd != null && a.asset_id === `CRYPTO:${a.code}:${a.side}`);
const allocationEvaluation = z.object({
  fit_from: tradingDay, fit_through: tradingDay, start_date: tradingDay, end_date: tradingDay,
  method: z.literal('HOLD_FROM_NEXT_CLOSE'), sessions: z.literal(20),
  cash_pct: weightPct, equal_weight_pct: weightPct, active_pp: z.number(),
  weights_pct: z.record(z.string(), weightPct),
  curve: z.array(z.object({
    date: tradingDay, hrp_pct: z.number(), equal_pct: z.number(), taiex_pct: z.number(),
  })).length(21),
});
const closeEnough = (x: number, y: number) => Math.abs(x - y) < 0.00001;
const unifiedReady = z.object({
  status: z.literal('success'), weights_source: z.literal('hierarchical_risk_parity'),
  currency: z.literal('TWD'), universe: z.enum(['CURRENT_SCAN','FIXED_BASKET']),
  source: z.enum(['demo_csv','local_csv','local_cache']), start_date: tradingDay, end_date: tradingDay,
  observations: z.number().int().min(20).max(252), cap_pct: weightPct,
  summary: z.object({
    diversification_ratio: z.number().positive(), tw_equity_allocation_pct: weightPct,
    crypto_perp_allocation_pct: weightPct, cash_pct: weightPct, portfolio_annual_vol_pct: z.number().positive(),
    cvar_95_daily_pct: z.number().nonnegative(), tail_count: z.number().int().positive(),
  }),
  allocations: z.array(assetRisk).min(2).max(24), evaluation: allocationEvaluation.nullable(),
}).refine(d => {
  const { allocations: rows, summary: s, evaluation: e } = d;
  const sum = (kind: 'TW_EQUITY' | 'CRYPTO_PERP') => rows.reduce(
    (total, a) => total + (kind === a.asset_class ? a.weight_pct : 0), 0);
  if (d.start_date >= d.end_date || new Set(rows.map(a => a.code)).size !== rows.length ||
      !closeEnough(sum('TW_EQUITY'), s.tw_equity_allocation_pct) ||
      !closeEnough(sum('CRYPTO_PERP'), s.crypto_perp_allocation_pct) ||
      !closeEnough(sum('TW_EQUITY') + sum('CRYPTO_PERP') + s.cash_pct, 100) ||
      !closeEnough(rows.reduce((n, a) => n + a.variance_share_pct, 0), 100) ||
      rows.some(a => a.weight_pct > d.cap_pct + 1e-6)) return false;
  if (d.universe === 'CURRENT_SCAN') return e === null;
  if (!e || e.fit_from >= e.fit_through || e.fit_through >= e.start_date || e.end_date !== d.end_date ||
      Object.keys(e.weights_pct).length !== rows.length ||
      !rows.every(a => e.weights_pct[a.asset_id] <= d.cap_pct + 1e-6)) return false;
  const first = e.curve[0], last = e.curve[e.curve.length - 1];
  return first.date === e.start_date && last.date === e.end_date &&
    first.hrp_pct === 0 && first.equal_pct === 0 && first.taiex_pct === 0 &&
    e.curve.every((p, i) => !i || p.date > e.curve[i-1].date) &&
    closeEnough(last.hrp_pct - last.equal_pct, e.active_pp) &&
    closeEnough(rows.reduce((n, a) => n + e.weights_pct[a.asset_id], e.cash_pct), 100) &&
    closeEnough(rows.length * e.equal_weight_pct + e.cash_pct, 100);
});
export const UnifiedPortfolioSchema = z.union([unifiedReady, z.object({
  status: z.enum(['error','DATA_UNAVAILABLE']), reason: S, message: S,
})]);

// ── GET /api/crypto/signals ──
export const CryptoSignalsSchema = z.union([
  z.object({
    status: z.literal('success'), basis: z.literal('RECORDED_HISTORY'), timezone: z.literal('Asia/Taipei'),
    total_recorded: z.number().int().nonnegative(),
    signals: z.array(z.object({
      symbol: z.string(), side: z.enum(['LONG','SHORT']), price: z.number().positive(),
      sl: N, tp: N, funding_pct: N, timestamp: z.string(), degraded: z.boolean(), score: N,
    })),
  }),
  z.object({status: z.enum(['error','DATA_UNAVAILABLE']), reason: S, error: S}),
]);

// ── GET /api/market/specs (v1.2.0 Global MarketSpec Registry) ──
export const MarketSpecItemSchema = z.object({
  code: z.string(),
  name: z.string(),
  currency: z.string(),
  lot_size: N,
  commission_rate: N,
  min_commission: N,
  buy_tax_rate: N,
  sell_tax_rate: N,
  etf_sell_tax_rate: N,
  day_trade_sell_tax_rate: N,
  ptm_levy_threshold: N,
  ptm_levy_amount: N,
  finra_taf_per_share: N,
  settlement_days: N,
}).passthrough();

export const MarketSpecsResponseSchema = z.object({
  status: S,
  markets: z.array(MarketSpecItemSchema),
}).passthrough();

// ── GET /api/market/friction_quote ──
export const FrictionQuoteSchema = z.object({
  impact_assumptions: z.object({ adv_shares: z.number(), daily_vol: z.number() }).nullish(),
  market: z.string(),
  currency: z.string(),
  notional: z.number(),
  commission: z.number(),
  tax: z.number(),
  levy: z.number(),
  total_statutory_cost: z.number(),
  statutory_bps: z.number(),
  tick_size: z.number(),
  snapped_price: z.number(),
  slippage: N,
  total_friction: N,
  friction_bps: N,
}).passthrough();

// ── GET /api/terminal/oms/audit_journal ──
export const OmsAuditEventSchema = z.object({
  seq: z.number(),
  timestamp_utc: z.string(),
  event_type: z.string(),
  order_id: z.string(),
  symbol: z.string(),
  action: z.string(),
  quantity: z.number(),
  price: z.number(),
  cash_after: z.number(),
  realized_pnl_after: z.number(),
  deficit_after: N,
  reason: S,
  prev_hash: S,
  entry_hash: S,
}).passthrough();

export const OmsAuditJournalSchema = z.object({
  chain_valid: z.boolean(),
  verdict: z.string(),
  total_events: z.number(),
  retained_events: N,
  fills: N,
  rejections: N,
  cancellations: N,
  forced_liquidations: N,
  persisted: B,
  head_hash: S,
  recent_events: z.array(OmsAuditEventSchema).nullish(),
}).passthrough();

// ── POST /api/terminal/optimize_portfolio (BL / SLSQP + HRP side-by-side) ──
export const HrpComparisonSchema = z.object({
  solver: S,
  linkage: S,
  ordered_symbols: z.array(z.string()).nullish(),
  weights: z.record(z.string(), z.number()),
  cash_weight: N,
  annual_volatility_pct: N,
  diversification_ratio: N,
  herfindahl_index: N,
  effective_n: N,
}).passthrough().nullish();

export const PortfolioCoverageSchema = z.object({
  status: z.literal('DATA_UNAVAILABLE'),
  reason: z.literal('INSUFFICIENT_SHARED_CLOSES'),
  per_symbol: z.record(z.string(), z.number().int().nonnegative()),
  common_closes: z.number().int().nonnegative(),
  required_closes: z.number().int().positive(),
});
export type PortfolioCoverage = z.infer<typeof PortfolioCoverageSchema>;

export const PortfolioOptimizeResponseSchema = z.object({
  herfindahl_index: N,
  effective_n: N,
  sample_start: S,
  sample_end: S,
  overlapping_bars: N,
  status: z.string(),
  objective: z.string(),
  solver: S,
  weights: z.record(z.string(), z.number()),
  cash_weight: N,
  expected_annual_return_pct: N,
  annual_volatility_pct: N,
  sharpe_ratio: N,
  sector_map: z.record(z.string(), z.string()).nullish(),
  sector_allocations: z.record(z.string(), z.number()).nullish(),
  max_sector_weight_limit: N,
  max_single_weight_limit: N,
  hrp_comparison: HrpComparisonSchema,
  diagnostics: z.array(z.string()).nullish(),
}).passthrough();
