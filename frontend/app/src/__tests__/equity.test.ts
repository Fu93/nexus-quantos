import { describe, expect, it } from 'vitest';
import { equityCsv, equityWindow, flatSince, longOnlyAllocation, matchedTaiex } from '../api/equity';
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
  it('averages each daily weight on the selected dates, including all-cash closes', () => {
    const points = sample.map((p, i) => ({
      ...p, cash: i === 0 ? 40 : 110, market_value: i === 0 ? 60 : 0,
    }));
    expect(longOnlyAllocation(points)).toEqual({ empty: 2, weights: [60, 0, 0], averagePct: 20 });
    expect(longOnlyAllocation(equityWindow(points, 2))).toEqual({ empty: 2, weights: [0, 0], averagePct: 0 });
    expect(longOnlyAllocation([])).toBeNull();
    expect(longOnlyAllocation(sample)).toBeNull();
    for (const bad of [{ total_equity: 0 }, { market_value: NaN }, { open_positions: 0 },
      { open_positions: null }, { cash: 39.99 }, { cash: 120, market_value: -20 }]) {
      expect(longOnlyAllocation([points[1], { ...points[0], ...bad }])).toBeNull();
    }
  });
  it('weights each index move at the preceding close, compounds and resets on window changes', () => {
    const points = sample.map((p, i) => ({
      ...p, cash: [50, 0, 110][i], market_value: [50, 110, 0][i], open_positions: i === 2 ? 0 : 1,
      benchmark_close: [100, 120, 108][i],
    }));
    const result = matchedTaiex(points);
    expect(result?.[0]).toBe(0);
    expect(result?.[1]).toBeCloseTo(10);
    expect(result?.[2]).toBeCloseTo(-1);
    expect(matchedTaiex(points.slice(1))?.[1]).toBeCloseTo(-10);
    expect(matchedTaiex([{ ...points[2], date: points[0].date }, points[1]])).toEqual([0, 0]);
    expect(equityCsv(points, 'demo', result)).toContain(',demo,-1.00000000');
    expect(matchedTaiex(points.slice(0, 1))).toBeNull();
    for (const invalid of [{ benchmark_close: 0 }, { benchmark_close: NaN }, { cash: 7 },
      { date: '2026-02-30' }, { date: points[0].date }, { date: '2026-12-01' }]) {
      expect(matchedTaiex([points[0], { ...points[1], ...invalid }])).toBeNull();
    }
  });
  it('keeps signed percentages numeric and escapes untrusted labels', () => {
    const csv = equityCsv([{ date: '2026-12-21', strategy: -1.752, benchmark: -13.7629 }], '=1+2');
    expect(csv).toContain(",-1.75200000,-13.76290000,'=1+2");
  });
});
