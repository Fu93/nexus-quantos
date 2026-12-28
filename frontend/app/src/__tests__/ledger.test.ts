import { describe, expect, it } from 'vitest';
import { executionCsv } from '../api/ledger';
import { ExecutionRecordSchema } from '../api/schemas';
import { equityCsv } from '../api/equity';

describe('reconciling ledger downloads', () => {
  it('preserves signed net amounts, dates and the same run ID as the equity export', () => {
    const trade = ExecutionRecordSchema.parse({
      stock_id: '2330', date: '2026-01-05', signal_date: '2026-01-02', exit_date: '2026-01-07',
      entry_price: 10.5, exit_price: 9.5, quantity: 10, pnl_net: -51.2, run_id: 'demo-123', reason: 'gap, SL',
    });
    const trades = executionCsv([trade]);
    expect(trades).toContain('demo-123,2330,2026-01-02,2026-01-05,2026-01-07,1,10,10.5,9.5,-51.2,"gap, SL"');
    const nav = equityCsv([{ date: '2026-01-07', strategy: -0.05, benchmark: -0.09 }], trade.run_id);
    expect(nav).toContain(',demo-123\r\n');
    expect(executionCsv([{ ...trade, reason: '=1+1', pnl_net: null }])).toContain("9.5,,'=1+1");
  });
});
