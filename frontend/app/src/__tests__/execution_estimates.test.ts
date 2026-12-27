import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import '../../../terminal_execution.js';

const execution = (window as unknown as { QuantosExecution: {
  matches: (response: unknown, request: unknown) => boolean;
  mount: (translate: (zh: string, en: string) => string, known: () => Promise<{known: boolean}>) => void;
} }).QuantosExecution;

const req = {
  symbol: '0050', side: 'BUY', execution_mode: 'SWING', total_shares: 1000,
  num_slices: 1, duration_minutes: 30, risk_aversion: 0
};
function estimate() {
  return {
    ...req, input_source: 'OBSERVED', as_of: '2026-12-18', initial_price: 90,
    total_duration_minutes: 30, risk_aversion_lambda: 0, adv_20_shares: 1000000,
    daily_volatility_pct: 1, minimum_commission_twd: 20, sell_tax_rate: 0, commission_rate: 0.000855,
    total_tax_twd: 0, total_commission_twd: 76.99, total_friction_twd: 76.99,
    tick_impact_twd: 50, estimated_total_cost_twd: 126.99, estimated_cash_flow_twd: -90126.99,
    gross_notional_twd: 90050, expected_cost_twd: 12, expected_slippage_bps: 1.33, cvar_95_twd: 130,
    cost_savings_vs_twap_twd: 0,
    slices: [{step: 1, time_minutes: 30, trade_shares: 1000, remaining_shares: 0, pct_of_total: 100,
      discrete_tick_price: 90.05, gross_notional: 90050, broker_commission: 76.99, transaction_tax: 0}],
  };
}
const el = (id: string) => document.getElementById(id) as HTMLInputElement;
const change = (id: string, value: string) => {
  el(id).value = value;
  el(id).dispatchEvent(new Event('input', { bubbles: true }));
};
function setup() {
  const doc = new DOMParser().parseFromString(readFileSync('../terminal.html', 'utf8'), 'text/html');
  document.body.replaceChildren(...['orderLots', 'orderCode', 'acPlanner'].map(id => doc.getElementById(id)!));
  change('orderLots', '1');
  change('orderCode', '0050');
  change('acDuration', '30');
  change('acIntervals', '1');
  change('acRisk', '0');
  execution.mount((_zh, en) => en, async () => ({known: true}));
}
const reply = (data: unknown) => ({ok: true, json: async () => ({status: 'success', data})});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

describe('Execution projection', () => {
  it('checks association and financial totals before rendering a schedule', () => {
    const valid = estimate();
    expect(execution.matches(valid, req)).toBe(true);
    for (const invalid of [
      {symbol: '2330'}, {side: 'SELL'}, {execution_mode: 'DAY_TRADE'}, {initial_price: 91},
      {risk_aversion_lambda: 1e-7}, {input_source: 'MIXED'}, {total_shares: 1001},
      {as_of: '2026-02-30'}, {as_of: 'latest'}, {daily_volatility_pct: null},
      {total_friction_twd: 100}, {tick_impact_twd: 51}, {estimated_cash_flow_twd: 90126.99},
      {estimated_total_cost_twd: 50}, {total_duration_minutes: 60}, {slices: []}, {slices: [null]},
    ]) expect(execution.matches({...valid, ...invalid}, req)).toBe(false);
    for (const invalid of [
      {step: 2}, {time_minutes: Infinity}, {trade_shares: 999}, {remaining_shares: 1}, {pct_of_total: 50},
      {discrete_tick_price: 91}, {broker_commission: -10}, {broker_commission: 77}, {transaction_tax: 1},
    ]) expect(execution.matches({...valid, slices: [{...valid.slices[0], ...invalid}]}, req)).toBe(false);
  });

  it('discards late responses even if the same ticker is selected again', async () => {
    let resume!: (data: unknown) => void;
    const deferred = new Promise(resolve => { resume = resolve; });
    const mock = vi.fn().mockReturnValueOnce(deferred).mockResolvedValueOnce(reply(estimate()));
    vi.stubGlobal('fetch', mock);
    setup();
    el('acRun').click();
    await vi.waitFor(() => expect(mock).toHaveBeenCalledTimes(1));
    change('orderCode', '2330');
    expect(mock.mock.calls[0][1].signal.aborted).toBe(true);
    change('orderCode', '0050');
    el('acRun').click();
    await vi.waitFor(() => expect(el('acStatus').dataset.state).toBe('success'));
    const old = {...estimate(), as_of: '2026-12-17'};
    resume(reply(old));
    await deferred;
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(el('acStatus').textContent).toContain('2026-12-18');
    expect(el('acScheduleTableBody').childElementCount).toBe(1);
    expect(el('acTotal').textContent).toBe('NT$126.99');
  });

  it('never substitutes a ticker or size and withholds unavailable figures', async () => {
    const mock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: 'DATA_UNAVAILABLE' }) });
    vi.stubGlobal('fetch', mock);
    setup();
    for (const ticker of ['', '  ', 'undefined', 'TWII']) {
      change('orderCode', ticker);
      expect(el('acRun').disabled).toBe(true);
    }
    change('orderCode', '0050');
    for (const size of ['', '2.5', '-4', '0', '1001']) {
      change('orderLots', size);
      expect(el('acRun').disabled).toBe(true);
    }
    expect(mock).not.toHaveBeenCalled();
    change('orderLots', '25');
    el('acRun').click();
    await vi.waitFor(() => expect(el('acStatus').textContent).toContain('21 consecutive'));
    expect(el('acResults').hidden).toBe(true);
    expect(el('acScheduleTableBody').childElementCount).toBe(0);
    expect(el('acRun').disabled).toBe(false);
    expect(el('acTotal').textContent).toBe('');
  });

  it('clears stale output on a failed refresh and allows a retry', async () => {
    const mock = vi.fn().mockResolvedValueOnce(reply(estimate())).mockRejectedValueOnce(new Error('offline'));
    vi.stubGlobal('fetch', mock);
    setup();
    el('acRun').click();
    await vi.waitFor(() => expect(el('acResults').hidden).toBe(false));
    el('acRun').click();
    expect(el('acResults').hidden).toBe(true);
    expect(el('acBars').childElementCount).toBe(0);
    await vi.waitFor(() => expect(el('acStatus').dataset.state).toBe('error'));
    expect(el('acRun').disabled).toBe(false);
    expect(el('acCash').textContent).toBe('');
  });
});
