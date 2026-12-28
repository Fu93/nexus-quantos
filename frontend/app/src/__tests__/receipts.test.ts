import { afterEach, describe, expect, it } from 'vitest';
import '../../../terminal_receipts.js';

type Ticket = Record<string, unknown>;
const { identify, checkReceipt, toCsv, charge, reconcileCash } = (window as unknown as { QuantosReceipts: {
  identify: (draft: Ticket) => {body: Ticket, clear: () => void};
  checkReceipt: (response: unknown, request: Ticket) => boolean;
  toCsv: (orders: Ticket[]) => string;
  charge: (gross: number, rate: number, minimum?: number) => number | null;
  reconcileCash: (orders: Ticket[], account: Ticket) => Ticket | null;
}}).QuantosReceipts;

const draft = {
  paper_session: 'a'.repeat(32), code: '2603', action: 'BUY', price: 275, lots: 1,
  order_type: 'LMT', algo_type: 'DIRECT', time_in_force: 'ROD', observed_close: 262,
  prev_close: 251.5, quote_date: '2026-12-21',
};
const request = {...draft, request_id: 'b'.repeat(32)};
const filled = {
  ...request, simulated: true, order_id: 'TW-OMS-EXAMPLE', status: 'FILLED', symbol: draft.code,
  reference_price: 251.5, quantity: 1000, filled_quantity: 1000, price: 262, limit_price: 275,
  execution_basis: 'settled_close', commission_twd: 224.01, tax_twd: 0, cash_before_twd: 10_000_000,
  cash_change_twd: -262_224.01, cash_after_twd: 9_737_775.99,
};

afterEach(() => sessionStorage.clear());

describe('Paper order delivery and export', () => {
  it('keeps the retry ID only for the same unconfirmed draft and paper account', () => {
    expect(() => identify({...draft, paper_session: ''})).toThrow('PAPER_SESSION_MISSING');
    const first = identify(draft);
    expect(first.body.request_id).toMatch(/^[a-f0-9]{32}$/);
    expect(identify({...draft}).body).toEqual(first.body);
    for (const diff of [{action:'SELL'}, {price: 274}, {lots: 2}, {paper_session: 'c'.repeat(32)}]) {
      const other = identify({...draft, ...diff});
      expect(other.body.request_id).not.toBe(first.body.request_id);
      other.clear();
    }
    expect(sessionStorage.length).toBe(1);
    first.clear();
    expect(sessionStorage.length).toBe(0);
    const another = identify(draft);
    expect(another.body.request_id).not.toBe(first.body.request_id);
    another.clear();
  });

  it('requires the quoted fill and both sides of the cash reconciliation', () => {
    expect(checkReceipt(filled, request)).toBe(true);
    for (const diff of [
      {symbol: '2303'}, {action: 'SELL'}, {paper_session: 'different'}, {simulated: false},
      {request_id: 'other'}, {quote_date: '2026-12-20'}, {order_type: 'MKT'}, {status: 'SUBMITTED'},
      {execution_basis: 'staged_limit'}, {limit_price: 262}, {price: 275}, {filled_quantity: 1},
      {tax_twd: 1}, {commission_twd: null}, {commission_twd: 224.02}, {cash_after_twd: 9_737_775.98},
      {cash_after_twd: 10_000_000, cash_change_twd: 0},
    ]) expect(checkReceipt({...filled, ...diff}, request)).toBe(false);
    const denial = {...filled, status: 'REJECTED', cash_after_twd: 10_000_000, cash_change_twd: 0,
      commission_twd: 0, filled_quantity: 0};
    expect(checkReceipt(denial, request)).toBe(true);
    expect(checkReceipt({...denial, tax_twd: 1}, request)).toBe(false);
    const staged = {...denial, status: 'SUBMITTED', execution_basis: 'staged_limit', algo_type: 'TWAP'};
    expect(checkReceipt(staged, {...request, algo_type: 'TWAP'})).toBe(true);
    expect(checkReceipt(staged, request)).toBe(false);
  });

  it('escapes formula-like strings without changing numeric debits or making up rejected fills', () => {
    const csv = toCsv([filled, {...filled, filled_quantity: 0, status: 'REJECTED', error_reason: '  =A1,"B"'}]);
    const lines = csv.split('\r\n');
    expect(lines[0]).toContain('limit_price,filled_price');
    expect(lines[1]).toContain(',275,262,224.01,0,10000000,-262224.01,9737775.99,');
    expect(lines[2]).toContain(',275,,');
    expect(lines[2]).toContain('"\'  =A1,""B"""');
    expect(csv).not.toContain(request.paper_session);
    expect(csv).not.toContain(request.request_id);
  });
});

describe('Paper cash statement', () => {
  const sell = {...filled, order_id: 'second', action: 'SELL', cash_before_twd: 9_737_775.99,
    cash_change_twd: 260_989.99, cash_after_twd: 9_998_765.98, tax_twd: 786};
  const account = {
    simulation: true, paper_session: draft.paper_session, session_order_count: 2,
    session_opening_cash_twd: 10_000_000, cash_balance_twd: 9_998_765.98,
  };

  it('charges per fill at the minimum or a half-up cent regardless of binary noise', () => {
    const rate = 0.000855;
    expect(charge(1000, rate, 20)).toBe(20);
    expect(charge(245000, rate, 20)).toBe(209.48);
    expect(charge(285500, rate, 20)).toBe(244.10);
    expect(charge(172500, rate, 20)).toBe(147.49);
    expect(charge(27000, rate, 20)).toBe(23.09);
    expect(charge(147200, rate, 20)).toBe(125.86);
    expect(charge(NaN, rate)).toBeNull();
    expect(charge(-1, rate)).toBeNull();
  });

  it('matches all account entries against integer cents, including both commissions and sale tax', () => {
    expect(reconcileCash([sell, filled], account)).toEqual({
      fills: 2, opening: 10_000_000, closing: 9_998_765.98, change: -1234.02,
      buys: 262000, sales: 262000, fees: 448.02, tax: 786,
    });
    expect(reconcileCash([sell, filled], {...account, session_order_count: 3})).toBeNull();
    expect(reconcileCash([sell, filled], {...account, cash_balance_twd: 9_998_765.99})).toBeNull();
    expect(reconcileCash([sell, filled], {...account, session_opening_cash_twd: null})).toBeNull();
    expect(reconcileCash([filled, sell], account)).toBeNull();
    expect(reconcileCash([sell, filled], {...account, simulation: false})).toBeNull();
    for (const diff of [
      {order_id: filled.order_id}, {paper_session: 'stale'}, {cash_change_twd: null},
      {execution_basis: 'staged_limit'}, {action: 'SHORT_SELL'}, {commission_twd: 224.011},
      {cash_before_twd: sell.cash_before_twd + 1, cash_after_twd: sell.cash_after_twd + 1},
    ]) {
      expect(reconcileCash([{...sell, ...diff}, filled], account)).toBeNull();
    }
  });
});
