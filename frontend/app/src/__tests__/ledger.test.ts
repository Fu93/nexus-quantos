import { describe, expect, it } from 'vitest';
import { executionCsv, tradeResult } from '../api/ledger';
import { ExecutionRecordSchema } from '../api/schemas';
import { equityCsv } from '../api/equity';

describe('reconciling ledger downloads', () => {
  it('separates pending orders, unpriced exits and dated gross returns in both locales', () => {
    const row = { stock_id: '2330', date: '2026-10-01', pnl_status: 'UNAVAILABLE' };
    const pending = ExecutionRecordSchema.parse({ ...row, status: 'PENDING' });
    expect(tradeResult(pending, false)).toBe('待進場');
    expect(pending.direction).toBeUndefined();
    expect(executionCsv([pending])).not.toContain(row.date);
    const closed = ExecutionRecordSchema.parse({ ...row, status: 'CLOSED', exit_date: '2026-10-02' });
    expect(tradeResult(closed, true)).toBe('Closed · P&L unavailable');
    const marked = ExecutionRecordSchema.parse({ ...row, status: 'OPEN', pnl_status: 'MARK_TO_MARKET',
      pnl_pct: 5, mark_date: '2026-10-02' });
    expect(tradeResult(marked, false)).toContain('未實現、未扣費 +5% · 2026-10-02');
    expect(executionCsv([marked])).toContain('OPEN,MARK_TO_MARKET,,2026-10-02,5');
  });

  it('preserves signed net amounts, dates and the same run ID as the equity export', () => {
    const trade = ExecutionRecordSchema.parse({
      stock_id: '2330', date: '2026-01-05', signal_date: '2026-01-02', exit_date: '2026-01-07',
      direction: 1, entry_price: 10.5, exit_price: 9.5, quantity: 10, pnl_net: -51.2, run_id: 'demo-123', reason: 'gap, SL',
    });
    const trades = executionCsv([trade]);
    expect(trades).toContain('demo-123,2330,2026-01-02,2026-01-05,2026-01-07,1,10,10.5,9.5,-51.2,"gap, SL"');
    const nav = equityCsv([{ date: '2026-01-07', strategy: -0.05, benchmark: -0.09 }], trade.run_id);
    expect(nav).toContain(',demo-123\r\n');
    expect(executionCsv([{ ...trade, reason: '=1+1', pnl_net: null }])).toContain("9.5,,'=1+1");
  });
});
