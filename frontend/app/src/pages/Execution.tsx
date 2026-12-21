import { useCallback, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useData } from '../store/DataProvider';
import { api } from '../api/client';
import { SectionHead } from '../components/primitives';
import type { ExecutionRecord } from '../api/types';
import EmptyState from '../components/EmptyState';

function ExecutionRow({ t, onOpenChart }: { t: ExecutionRecord; onOpenChart: (code: string) => void }) {
  const colorClass =
    t.slip_type === 'gain'
      ? 'var(--gain)'
      : t.slip_type === 'crit'
        ? 'var(--crit)'
        : t.slip_type === 'pending'
          ? 'var(--warn)'
          : t.slip_type === 'neutral'
            ? 'var(--text-mid)'
            : 'var(--loss)';
  const isLong = t.direction !== -1;
  const dirLabel = isLong ? '多' : '空';
  const periodLabel =
    t.period === 'long' ? '長線' : t.period === 'mid' ? '中線' : t.period === 'short' ? '短線' : '';
  return (
    <tr>
      <td className="ticker">
        <span style={{ marginRight: 8 }}>{t.stock_id}</span>
        <button
          type="button"
          className="btn-secondary"
          style={{ padding: '1px 6px', fontSize: 11 }}
          onClick={() => onOpenChart(t.stock_id.trim().split(/\s+/)[0])}
        >
          2K 圖
        </button>
      </td>
      <td>
        <span className={`badge ${isLong ? 'long' : 'short'}`}>
          {dirLabel}
          {periodLabel ? `·${periodLabel}` : ''}
        </span>
      </td>
      <td className="mono">{t.date}</td>
      <td className="mono price">{t.price != null ? t.price : '—'}</td>
      <td className="mono price">{t.exec_price != null ? t.exec_price : '—'}</td>
      <td className="mono" style={{ color: colorClass }}>
        {t.slip_pct}
      </td>
      <td className="section-sub">{t.reason}</td>
    </tr>
  );
}

export default function Execution() {
  const { data } = useData();
  const navigate = useNavigate();
  const [records, setRecords] = useState<ExecutionRecord[] | null>(null);
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [countText, setCountText] = useState('');

  // 使用區域 state 或 provider data
  const exec = records ?? data.execution;

  const loadFiltered = useCallback(async () => {
    const result = await api.execution(startDate || undefined, endDate || undefined);
    setRecords(result);
    const n = result?.length ?? 0;
    const rangeText =
      startDate && endDate
        ? `${startDate} ~ ${endDate}`
        : startDate
          ? `${startDate} 起`
          : endDate
            ? `截至 ${endDate}`
            : '全部';
    setCountText(`顯示 ${n} 筆（${rangeText}）`);
  }, [startDate, endDate]);

  const handleClear = useCallback(() => {
    setStartDate('');
    setEndDate('');
    setRecords(null);
    setCountText('');
  }, []);

  // 初始顯示全部筆數
  const totalCount =
    countText ||
    (data.execution ? `顯示 ${data.execution.length} 筆（全部）` : '');

  return (
    <div className="view">
      <SectionHead
        title="實單執行追蹤"
        sub="Paper Trade 模擬下單：訊號隔日 T+1 進場，自動記錄策略進出場與損益"
      />

      <div className="card exec-filter-row">
        <span style={{ fontSize: 13, color: 'var(--text-mid)' }}>日期篩選（含兩端）：</span>
        <label>
          從
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
          />
        </label>
        <label>
          到
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />
        </label>
        <button className="btn-primary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={loadFiltered}>
          套用
        </button>
        <button className="btn-secondary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={handleClear}>
          清除
        </button>
        <span className="exec-filter-count">{totalCount}</span>
      </div>

      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <table>
          <thead>
            <tr>
              <th>股號</th>
              <th>方向 / 週期</th>
              <th>進場日</th>
              <th>進場價</th>
              <th>出場價</th>
              <th>狀態 / 損益</th>
              <th>說明</th>
            </tr>
          </thead>
          <tbody>
            {exec && exec.length > 0 ? (
              exec.map((t, i) => (
                <ExecutionRow
                  key={`${t.stock_id}-${t.date}-${i}`}
                  t={t}
                  onOpenChart={(code) => navigate(`/charts?symbol=${encodeURIComponent(code)}`)}
                />
              ))
            ) : (
              <tr>
                <td colSpan={7}>
                  {exec ? (
                    <EmptyState
                      icon="[EMPTY]"
                      title="近期無交易紀錄"
                      description="paper_only 模式下無實際訂單，或管線尚未產生交易紀錄。"
                    />
                  ) : (
                    <div style={{ textAlign: 'center', color: 'var(--text-dim)', padding: '20px' }}>載入中...</div>
                  )}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <details className="exec-help">
        <summary>狀態說明</summary>
        <p>
          <span className="badge long">多·短線</span>＝多頭倉位；
          <span className="badge short">空·短線</span>＝放空倉位；
          <span className="exec-help-warn">待進場</span>
          ＝已達 T+1 但當日收盤價尚未寫入（等每日管線收盤後補價）；
          <span className="exec-help-muted">未出場</span>
          ＝已進場、尚未觸發停損/停利；
          <span className="exec-help-gain">正值 %</span>
          ＝已出場獲利；
          <span className="exec-help-loss">負值 %</span>
          ＝已出場虧損（模擬盈虧，空單損益已反轉計算）。
        </p>
      </details>
    </div>
  );
}