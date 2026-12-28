import { csvCell } from './ledger';
import type { EquityPoint } from './types';

/** Compare identical closing dates. Prefer unrounded account and benchmark
 * observations so switching windows never compounds display rounding. */
export function equityWindow(points: EquityPoint[], sessions: number) {
  const slice = points.slice(-sessions);
  const first = slice[0];
  if (!first) return [];
  const relative = (value: number, base: number) => ((value / base) - 1) * 100;
  return slice.map((pt) => ({
    ...pt,
    benchmark: pt.benchmark_close != null && first.benchmark_close != null && first.benchmark_close > 0
      ? relative(pt.benchmark_close, first.benchmark_close)
      : relative(100 + pt.benchmark, 100 + first.benchmark),
    strategy: pt.total_equity != null && first.total_equity != null && first.total_equity > 0
      ? relative(pt.total_equity, first.total_equity)
      : pt.strategy != null && first.strategy != null && first.strategy > -100
        ? relative(100 + pt.strategy, 100 + first.strategy)
        : null,
  }));
}

/** Never infer cash holdings from a flat price or today's risk state. */
export function flatSince(points: EquityPoint[]): string | null {
  let i = points.length;
  while (i > 0 && points[i - 1].open_positions === 0) i--;
  return i + 1 < points.length ? points[i].date : null;
}

/** Equally weight the observed closing allocations, including cash-only days.
 * Net market value cannot describe gross exposure on a long/short book. */
export function longOnlyAllocation(points: EquityPoint[]) {
  if (!points.length) return null;
  let empty = 0;
  const weights: number[] = [];
  for (const point of points) {
    const { total_equity: nav, cash, market_value: market, open_positions: held } = point;
    if (nav == null || cash == null || market == null || held == null ||
        ![nav, cash, market].every(Number.isFinite) || !Number.isInteger(held) ||
        nav <= 0 || cash < 0 || market < 0 || held < 0 || (held === 0) !== (market === 0) ||
        Math.abs(cash + market - nav) > 0.005) return null;
    if (held === 0) empty++;
    weights.push(100 * market / nav);
  }
  return { empty, weights, averagePct: weights.reduce((a, b) => a + b, 0) / points.length };
}

/** Compound the next close-to-close price move using only the prior close's
 * invested fraction. Cash earns zero and the comparison incurs no costs. */
export function matchedTaiex(points: EquityPoint[]) {
  const allocation = longOnlyAllocation(points);
  if (!allocation || points.length < 2) return null;
  const returns = [0];
  let wealth = 1;
  let previous = 0;
  for (const [i, { date, benchmark_close: close }] of points.entries()) {
    if (close == null || !Number.isFinite(close) || close <= 0 ||
        !/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(date)) ||
        new Date(date).toISOString().slice(0, 10) !== date ||
        (i && date <= points[i - 1].date)) return null;
    if (i) {
      wealth *= 1 + allocation.weights[i - 1] / 100 * (close / previous - 1);
      if (!Number.isFinite(wealth * 100) || wealth <= 0) return null;
      returns.push((wealth - 1) * 100);
    }
    previous = close;
  }
  return returns;
}

export function equityCsv(points: EquityPoint[], runId?: string | null, matched?: number[] | null) {
  const header = 'date,total_equity_twd,cash_twd,market_value_twd,open_positions,taiex_close,strategy_pct,taiex_pct,run_id' +
    (matched ? ',matched_taiex_pct' : '');
  const rows = points.map((p, i) => [
    ...[p.date, p.total_equity, p.cash, p.market_value, p.open_positions, p.benchmark_close].map(csvCell),
    p.strategy?.toFixed(8) ?? '', p.benchmark.toFixed(8), csvCell(runId),
    ...(matched ? [matched[i].toFixed(8)] : []),
  ].join(','));
  return [header, ...rows].join('\r\n') + '\r\n';
}
