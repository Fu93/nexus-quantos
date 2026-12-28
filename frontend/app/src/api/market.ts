import type { OverviewData, RealtimeMarketData } from './types';

const missing = { price: null, change: null, date: null, amount: null, source: null };

/** Select one observation. A missing field never inherits another session's value. */
export function marketObservation(
  overview: OverviewData | null | undefined,
  live: RealtimeMarketData | null | undefined,
  frozen: boolean,
) {
  const source = overview?.twse_source;
  const historical = frozen || source === 'FROZEN_SNAPSHOT';
  const hasClose = overview?.twse_close != null && overview.twse_close > 0;
  if (!historical && live !== undefined) {
    if (live && !live.stale && live.index != null && live.index > 0 && live.quote_date &&
        (!overview?.twse_date || live.quote_date >= overview.twse_date)) {
      return { price: live.index, change: live.change_pct ?? null, date: live.quote_date,
        amount: live.volume_100m ?? null, source: 'TWSE_MIS' };
    }
    if (source !== 'TAIEX_CLOSE') return missing;
  }
  if (!hasClose || (frozen && source !== 'FROZEN_SNAPSHOT')) return missing;
  if (source !== 'TAIEX_CLOSE' && source !== 'FROZEN_SNAPSHOT' && source !== 'TWSE_MIS') return missing;
  return {
    price: overview.twse_close,
    change: source === 'TAIEX_CLOSE' ? null : overview.twse_change ?? null,
    date: overview.twse_date ?? null,
    amount: source === 'TWSE_MIS' ? overview.volume_billion : null,
    source,
  };
}
