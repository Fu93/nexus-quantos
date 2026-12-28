import { describe, expect, it } from 'vitest';
import { marketObservation } from '../api/market';
import { OverviewSchema, RealtimeMarketSchema } from '../api/schemas';
import type { OverviewData, RealtimeMarketData } from '../api/types';

const overview: OverviewData = {
  regime: { regime: 'bear' }, exposure: 0, sma200: null,
  twse_date: '2026-12-18', twse_source: 'TWSE_MIS', twse_close: 33500,
  twse_change: -1.2, volume_billion: '4123.12',
};
const live: RealtimeMarketData = {
  quote_date: '2026-12-24', index: 38040.02, change_pct: null, volume_100m: null,
};

describe('market observation', () => {
  it('does not attach a previous percentage or turnover to a new level', () => {
    expect(marketObservation(overview, live, false)).toEqual({
      price: 38040.02, change: null, date: '2026-12-24', amount: null, source: 'TWSE_MIS',
    });
    expect(marketObservation(overview, { ...live, change_pct: 0 }, false).change).toBe(0);
  });

  it('clears failed, stale and out-of-order MIS observations', () => {
    expect(marketObservation(overview, undefined, false).price).toBe(33500);
    for (const bad of [null, { ...live, stale: true }, { ...live, index: 0 },
      { ...live, quote_date: '2026-12-14' }, { ...live, quote_date: null }]) {
      expect(marketObservation(overview, bad, false).price).toBeNull();
    }
  });

  it('keeps a dated historical close separate from an unavailable MIS reading', () => {
    const eod = { ...overview, twse_source: 'TAIEX_CLOSE' };
    expect(marketObservation(eod, null, false)).toEqual({
      price: 33500, change: null, date: '2026-12-18', amount: null, source: 'TAIEX_CLOSE',
    });
    expect(marketObservation({ ...eod, twse_close: null }, null, false).price).toBeNull();
  });

  it('never substitutes a real-time feed for a frozen session', () => {
    const snapshot = { ...overview, twse_source: 'FROZEN_SNAPSHOT' };
    expect(marketObservation(snapshot, live, true).date).toBe('2026-12-18');
    expect(marketObservation(overview, live, true).price).toBeNull();
    expect(marketObservation(snapshot, live, false).price).toBe(33500);
  });

  it('preserves quote provenance through response validation', () => {
    const proxy = { ...overview, regime_symbol: '0050', exposure: null, twse_close: null };
    expect(OverviewSchema.parse(proxy)).toEqual(proxy);
    expect(RealtimeMarketSchema.parse({ ...live, stale: true })).toEqual({ ...live, stale: true });
  });
});
