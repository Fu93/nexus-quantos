import { describe, expect, it } from 'vitest';
import { equityCsv, equityWindow, flatSince } from '../api/equity';
import { PerformanceSchema } from '../api/schemas';

const sample = [
  { date: '2026-12-16', total_equity: 100, benchmark_close: 81, strategy: -1, benchmark: 3, open_positions: 1 },
  { date: '2026-12-17', total_equity: 110, benchmark_close: 90, strategy: 0, benchmark: 0, open_positions: 0 },
  { date: '2026-12-18', total_equity: 110, benchmark_close: 99, strategy: 0, benchmark: 10, open_positions: 0 },
];

describe('observed equity', () => {
  it('uses raw observations and rebases the full window as well as shorter slices', () => {
    const full = equityWindow(sample, 120);
    expect(full[0].strategy).toBe(0);
    expect(full[2].strategy).toBeCloseTo(10);
    expect(full[2].benchmark).toBeCloseTo((99 / 81 - 1) * 100);
    const short = equityWindow(sample, 2);
    expect(short[1].strategy).toBe(0);
    expect(short[1].benchmark).toBeCloseTo(10);
    expect(equityCsv(short)).toContain('2026-12-18,110,,,0,99,0.00000000,10.00000000');
  });
  it('requires observed empty positions even when the return is flat', () => {
    expect(flatSince(sample)).toBe('2026-12-17');
    expect(flatSince(sample.map((p) => ({ ...p, open_positions: 1 })))).toBeNull();
    expect(flatSince(sample.map((p) => ({ ...p, open_positions: null })))).toBeNull();
  });
  it('preserves the daily observations across the API boundary', () => {
    const parsed = PerformanceSchema.parse({ basis: 'backtest_mtm', equity_curve: sample });
    expect(parsed?.equity_curve?.[0]).toMatchObject(sample[0]);
  });
  it('keeps signed percentages numeric and escapes untrusted labels', () => {
    const csv = equityCsv([{ date: '2026-12-21', strategy: -1.752, benchmark: -13.7629 }], '=1+2');
    expect(csv).toContain(",-1.75200000,-13.76290000,'=1+2");
  });
});
