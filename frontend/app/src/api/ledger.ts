import type { ExecutionRecord, HistoricalReview } from './types';

/** Keep negative numeric values numeric. Treat all label cells as data. */
export function csvCell(value: string | number | null | undefined) {
  if (value == null) return '';
  if (typeof value === 'number') return String(value);
  const text = /^\s*[=+@-]/.test(value) ? "'" + value : value;
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

export function executionCsv(records: ExecutionRecord[]) {
  const header = 'run_id,symbol,signal_date,entry_date,exit_date,direction,quantity,entry_price,exit_price,pnl_net_twd,reason,charges_twd,fixed_slippage_twd,impact_ticks_twd,commission_twd,tax_twd,gap_haircut_twd';
  const rows = records.map(r => [
    r.run_id, r.stock_id, r.signal_date, r.date, r.exit_date, r.direction,
    r.quantity, r.price, r.exec_price, r.pnl_net, r.reason, r.costs,
    r.fixed_slippage_twd, r.impact_ticks_twd, r.commission_twd, r.tax_twd, r.gap_haircut_twd,
  ].map(csvCell).join(','));
  return [header, ...rows].join('\r\n') + '\r\n';
}

export function reviewCsv(review: HistoricalReview, table: 'decisions' | 'sessions', run: string) {
  const rows = review[table];
  if (!rows.length) return '';
  const fields = Object.keys(rows[0]);
  return [
    ['run_id', ...fields].join(','),
    ...rows.map((row) => {
      const cells: Record<string, string | number | null> = row;
      return [run, ...fields.map((key) => cells[key])].map(csvCell).join(',');
    }),
  ].join('\r\n') + '\r\n';
}

export function downloadCsv(filename: string, csv: string) {
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
