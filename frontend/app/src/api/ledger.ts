import type { ExecutionRecord } from './types';

/** Keep negative numeric values numeric. Treat all label cells as data. */
export function csvCell(value: string | number | null | undefined) {
  if (value == null) return '';
  if (typeof value === 'number') return String(value);
  const text = /^\s*[=+@-]/.test(value) ? "'" + value : value;
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

export function executionCsv(records: ExecutionRecord[]) {
  const header = 'run_id,symbol,signal_date,entry_date,exit_date,direction,quantity,entry_price,exit_price,pnl_net_twd,reason';
  const rows = records.map(r => [
    r.run_id, r.stock_id, r.signal_date, r.date, r.exit_date, r.direction,
    r.quantity, r.price, r.exec_price, r.pnl_net, r.reason,
  ].map(csvCell).join(','));
  return [header, ...rows].join('\r\n') + '\r\n';
}

export function downloadCsv(filename: string, csv: string) {
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
