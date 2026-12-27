import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen, cleanup } from '@testing-library/react';
import { UnifiedPortfolioSchema } from '../api/schemas';
import { api } from '../api/client';
import { downloadCsv } from '../api/ledger';
import type { UnifiedPortfolioResponse } from '../api/types';
import { LocaleProvider } from '../i18n/useLocale';
import AllocationStudy, { SignalArchive } from '../components/AllocationStudy';

vi.mock('../api/client', () => ({api: { unifiedPortfolio: vi.fn(), cryptoSignals: vi.fn() }}));
vi.mock('../api/ledger', async importOriginal => ({
  ...await importOriginal<typeof import('../api/ledger')>(), downloadCsv: vi.fn(),
}));

function example() {
  const codes = ['2330', '2603', '2881', '2412'];
  const dates = ['11-20','11-23','11-24','11-25','11-26','11-27','11-30','12-01','12-02','12-03',
    '12-04','12-07','12-08','12-09','12-10','12-11','12-14','12-15','12-16','12-17','12-18'];
  return {
    status: 'success', source: 'demo_csv', currency: 'TWD', weights_source: 'hierarchical_risk_parity',
    universe: 'FIXED_BASKET', observations: 60, cap_pct: 40, start_date: '2026-09-18', end_date: '2026-12-18',
    summary: {
      portfolio_annual_vol_pct: 20, cash_pct: 0, tw_equity_allocation_pct: 100, crypto_perp_allocation_pct: 0,
      diversification_ratio: 1.4, cvar_95_daily_pct: 2, tail_count: 3,
    },
    allocations: codes.map(code => ({
      code, name: code, asset_id: 'TW:' + code, asset_class: 'TW_EQUITY', side: 'LONG',
      close_price: 101, volatility_pct: 28, variance_share_pct: 25, weight_pct: 25,
    })),
    evaluation: {
      method: 'HOLD_FROM_NEXT_CLOSE', fit_from: '2026-08-20', fit_through: '2026-11-19',
      start_date: '2026-11-20', end_date: '2026-12-18', sessions: 20, active_pp: -2,
      cash_pct: 0, equal_weight_pct: 25, weights_pct: {'TW:2330': 20,'TW:2603': 30,'TW:2881': 25,'TW:2412': 25},
      curve: dates.map((day, i) => ({date: '2026-' + day, hrp_pct: i/10, equal_pct: i/5, taiex_pct: -i/5})),
    },
  };
}

beforeEach(() => {
  window.history.replaceState(null, '', '/execution?lang=en');
  window.localStorage.clear();
  vi.resetAllMocks();
});
afterEach(cleanup);

describe('Matched portfolio study', () => {
  it('rejects missing cash, misaligned dates, changed asset identities and over-allocation', () => {
    expect(UnifiedPortfolioSchema.safeParse(example()).success).toBe(true);
    const corrupt: Array<(d: ReturnType<typeof example>) => void> = [
      d => {d.summary.cash_pct = 10;}, d => {d.allocations[0].asset_id = 'TW:0000';},
      d => {d.allocations[0].variance_share_pct = 12;}, d => {d.evaluation.curve[20].hrp_pct = -30;},
      d => {d.evaluation.curve[4].date = d.evaluation.curve[5].date;},
      d => {d.evaluation.fit_through = d.evaluation.start_date;},
      d => {d.evaluation.weights_pct['TW:2330'] += 1;}, d => {d.evaluation.curve.shift();},
      d => {d.evaluation.curve[0].taiex_pct = 10;}, d => {d.cap_pct = 23;},
      d => {d.allocations[0].close_price = 0;}, d => {d.summary.tw_equity_allocation_pct -= 2;},
    ];
    for (const alter of corrupt) {
      const obj = example();
      alter(obj);
      expect(UnifiedPortfolioSchema.safeParse(obj).success).toBe(false);
    }
  });

  it('exports both weight dates, inspects the curve and clears the entire report after editing', async () => {
    vi.mocked(api.unifiedPortfolio).mockResolvedValueOnce(UnifiedPortfolioSchema.parse(example()));
    render(<LocaleProvider><AllocationStudy demo /></LocaleProvider>);
    expect(await screen.findByText('-2.00 pp')).toBeTruthy();
    expect(api.unifiedPortfolio).toHaveBeenCalledWith('2330,2603,2881,2412', 60, 40);
    const slider = screen.getByRole('slider');
    fireEvent.change(slider, {target:{value:'0'}});
    expect(slider.getAttribute('aria-valuetext')).toContain('2026-11-20 · HRP 0.00%');
    fireEvent.click(screen.getByText('Final close'));
    expect(slider.getAttribute('aria-valuetext')).toContain('2026-12-18 · HRP 2.00%');
    fireEvent.click(screen.getByText('Weights CSV'));
    const exports = vi.mocked(downloadCsv).mock.calls;
    expect(exports[0][1]).toContain('TW:2330,LONG,101,,25,28,25,2026-11-19,20');
    expect(exports[0][1]).toContain('CASH:TWD');
    fireEvent.click(screen.getByText('Curve CSV'));
    expect(exports[1][1].trim().split('\r\n')).toHaveLength(22);
    fireEvent.change(screen.getByLabelText('Asset cap'), {target:{value:'20'}});
    expect(screen.queryByRole('slider')).toBeNull();
    expect(screen.queryByText('Weights CSV')).toBeNull();
  });

  it('ignores late responses and refuses a report for another basket', async () => {
    let resume!: (value: UnifiedPortfolioResponse) => void;
    const pending = new Promise<UnifiedPortfolioResponse>(resolve => {resume = resolve;});
    vi.mocked(api.unifiedPortfolio).mockReturnValueOnce(pending)
      .mockResolvedValueOnce(UnifiedPortfolioSchema.parse(example()));
    render(<LocaleProvider><AllocationStudy demo /></LocaleProvider>);
    fireEvent.click(screen.getByText('ETF'));
    expect(await screen.findByText('MISMATCHED_STUDY')).toBeTruthy();
    await act(async () => {resume(UnifiedPortfolioSchema.parse(example()));});
    expect(screen.queryByRole('slider')).toBeNull();
    expect(screen.getByText('MISMATCHED_STUDY')).toBeTruthy();
  });

  it('queries the recorded archive only on demand and shows funding in percentage points', async () => {
    vi.mocked(api.cryptoSignals).mockResolvedValueOnce({
      status: 'success', basis: 'RECORDED_HISTORY', timezone: 'Asia/Taipei', total_recorded: 1,
      signals: [{symbol:'BTCUSDT', side:'SHORT', price: 100, funding_pct:.01, timestamp:'2026-12-18 16:00', degraded:false}],
    }).mockResolvedValueOnce(null);
    render(<LocaleProvider><SignalArchive /></LocaleProvider>);
    expect(api.cryptoSignals).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Read archive'));
    expect(await screen.findByText('Funding 0.0100%')).toBeTruthy();
    expect(screen.getByText('2026-12-18 16:00')).toBeTruthy();
    fireEvent.click(screen.getByText('Read archive'));
    expect(await screen.findByText(/No verifiable records/)).toBeTruthy();
    expect(screen.queryByText('Funding 0.0100%')).toBeNull();
  });
});
