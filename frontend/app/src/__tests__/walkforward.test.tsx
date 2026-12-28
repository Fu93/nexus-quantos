import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { LocaleProvider } from '../i18n/useLocale';
import { WalkforwardSchema } from '../api/schemas';
import Walkforward from '../pages/Walkforward';

const { data, ensureSlice } = vi.hoisted(() => ({
  data: { walkforward: null as unknown, sliceErrors: { walkforward: false } },
  ensureSlice: vi.fn(),
}));
vi.mock('../store/DataProvider', () => ({ useData: () => ({ data, ensureSlice }) }));

const audit = {
  train_days: 80, test_days: 30, step_days: 30, unused_sessions: 19, cash_windows: 1, comparable_windows: 0,
  oos_avg_return: -2.496787, oos_positive_ratio: 0.25, avg_overfit_ratio: null, is_overfitted: null,
  consistency_score: null, recommendation: 'INSUFFICIENT_COMPARABLE_WINDOWS',
  windows: [{
    window_id: 0, is_period: '2026-01-23 ~ 2026-05-29', oos_period: '2026-06-01 ~ 2026-07-14',
    is_return: null, oos_return: 0, is_trades: 0, oos_trades: 0,
    best_stop_mult: null, best_max_hold: null, overfit_ratio: null, status: 'NO_FIT',
  }],
};

function show(lang = 'en') {
  history.replaceState({}, '', `/walkforward?lang=${lang}`);
  return render(<LocaleProvider><Walkforward /></LocaleProvider>);
}

afterEach(() => {
  cleanup();
  data.walkforward = null;
  data.sliceErrors.walkforward = false;
  ensureSlice.mockClear();
  localStorage.clear();
  history.replaceState({}, '', '/');
});

describe('Walk-forward evidence', () => {
  it('preserves the distinction between percentages, fractions and missing ratios', () => {
    data.walkforward = WalkforwardSchema.parse(audit);
    const { container } = show();
    expect(container.textContent).toContain('-2.50%');
    expect(container.textContent).toContain('25.00%');
    expect(container.textContent).toContain('19 trailing sessions');
    expect(container.textContent).toContain('Too few comparable observations');
    expect(container.textContent).not.toMatch(/[\u4e00-\u9fff]|NaN|Infinity|undefined/);
    expect(screen.getByText('No fit')).toBeTruthy();
    expect(screen.getByText('0.00%')).toBeTruthy();
    expect(WalkforwardSchema.safeParse({ ...audit, oos_positive_ratio: 25 }).success).toBe(false);
  });

  it('exposes a translated risk warning, selected parameters and test exit count', () => {
    data.walkforward = WalkforwardSchema.parse({
      ...audit, is_overfitted: true, avg_overfit_ratio: -0.795758,
      windows: [{ ...audit.windows[0], is_return: 8.664914, oos_return: -4.91756, is_trades: 81,
        oos_trades: 21, status: 'OVERFIT', best_stop_mult: 3, best_max_hold: 20, overfit_ratio: -1.513401 }],
    });
    const { container } = show('zh-TW');
    expect(container.textContent).toContain('樣本外報酬明顯衰減');
    expect(screen.getByText('3× / 20 日')).toBeTruthy();
    expect(screen.getByText('21')).toBeTruthy();
    expect(screen.getByText('-4.92%')).toBeTruthy();
    expect(screen.getByText('衰減風險')).toBeTruthy();
  });

  it('distinguishes a failed request from active computation and offers an uncached retry', () => {
    data.sliceErrors.walkforward = true;
    show();
    expect(screen.getByRole('status').textContent).toContain('Could not load');
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(ensureSlice).toHaveBeenLastCalledWith('walkforward', true);
  });
});
