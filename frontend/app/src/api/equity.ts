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

export function equityCsv(points: EquityPoint[], runId?: string | null) {
  const header = 'date,total_equity_twd,cash_twd,market_value_twd,open_positions,taiex_close,strategy_pct,taiex_pct,run_id';
  const rows = points.map((p) => [
    ...[p.date, p.total_equity, p.cash, p.market_value, p.open_positions, p.benchmark_close].map(csvCell),
    p.strategy?.toFixed(8) ?? '', p.benchmark.toFixed(8), csvCell(runId),
  ].join(','));
  return [header, ...rows].join('\r\n') + '\r\n';
}
