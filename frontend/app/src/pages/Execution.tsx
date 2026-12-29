import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useData, useTrustState } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay, localizeExitReason } from '../i18n/localizeData';
import { api } from '../api/client';
import { Card, SectionHead } from '../components/primitives';
import AllocationStudy, { SignalArchive } from '../components/AllocationStudy';
import type {
  ExecutionRecord,
  FrictionQuoteData,
  MarketSpecItem,
  OmsAuditJournalData,
} from '../api/types';
import OptimizerLab from '../components/OptimizerLab';
import { downloadCsv, executionCsv, tradeResult } from '../api/ledger';
import EmptyState from '../components/EmptyState';

function ExecutionRow({
  t: rec,
  onOpenChart,
  isEn,
  tr,
}: {
  t: ExecutionRecord;
  onOpenChart: (code: string) => void;
  isEn: boolean;
  tr: (zh: string, en: string) => string;
}) {
  const disp = formatTickerDisplay(rec.stock_id, isEn);
  const colorClass =
    rec.slip_type === 'gain'
      ? 'var(--gain)'
      : rec.slip_type === 'crit'
        ? 'var(--crit)'
        : rec.slip_type === 'pending'
          ? 'var(--warn)'
          : rec.slip_type === 'neutral'
            ? 'var(--text-mid)'
            : 'var(--loss)';
  const isLong = rec.direction !== -1;
  const dirLabel = rec.direction == null ? '—' : isLong ? tr('多', 'L') : tr('空', 'S');
  const periodLabel =
    rec.period === 'long'
      ? tr('長線', 'Long')
      : rec.period === 'mid'
        ? tr('中線', 'Mid')
        : rec.period === 'short'
          ? tr('短線', 'Short')
          : '';
  const slipDisplay = tradeResult(rec, isEn);
  return (
    <tr>
      <td className="ticker">
        <span style={{ marginRight: 8 }}>
          {disp.code}
          {disp.name && <span className="ticker-inline-name" style={{ fontWeight: 400 }}>{disp.name}</span>}
        </span>
        <button
          type="button"
          className="row-ghost-btn"
          onClick={() => onOpenChart(disp.code)}
        >
          {tr('看圖 ↗', 'Chart ↗')}
        </button>
      </td>
      <td>
        <span className={`badge ${isLong ? 'long' : 'short'}`}>
          {dirLabel}
          {periodLabel ? `·${periodLabel}` : ''}
        </span>
      </td>
      <td className="mono" data-label={tr('訊號', 'Signal')}>{rec.signal_date ?? '—'}</td>
      <td className="mono" data-label={tr('進場', 'Entered')}>{rec.status === 'PENDING' ? '—' : rec.date}</td>
      <td className="mono" data-label={tr('出場', 'Exited')}>{rec.exit_date ?? '—'}</td>
      <td className="mono" data-label={tr('股數', 'Shares')}>{rec.quantity?.toLocaleString('en-US') ?? '—'}</td>
      <td className="mono price" data-label={tr('進場價', 'Entry')}>{rec.price != null ? rec.price.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 }) : '—'}</td>
      <td className="mono price" data-label={tr('出場價', 'Exit')}>{rec.exec_price != null ? rec.exec_price.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 }) : '—'}</td>
      <td className="mono" style={{ color: colorClass, fontWeight: 600 }}>
        {rec.pnl_net != null
          ? `${rec.pnl_net.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} (${slipDisplay})`
          : slipDisplay}
        {rec.fixed_slippage_twd != null && rec.impact_ticks_twd != null && rec.commission_twd != null &&
          rec.tax_twd != null && rec.gap_haircut_twd != null ? (
          <small className="trade-charges">
            {tr('滑價', 'Slippage')} {rec.fixed_slippage_twd.toFixed(2)} · {tr('衝擊與檔位', 'Impact & ticks')} {rec.impact_ticks_twd.toFixed(2)}
            <br />{tr('手續費', 'Fees')} {rec.commission_twd.toFixed(2)} · {tr('稅', 'Tax')} {rec.tax_twd.toFixed(2)}
            {rec.gap_haircut_twd > 0 && <> · {tr('跳空折減', 'Gap haircut')} {rec.gap_haircut_twd.toFixed(2)}</>}
          </small>
        ) : rec.costs != null && (
          <small className="trade-charges">{tr('已扣費用', 'Charges included')} {rec.costs.toFixed(2)}</small>
        )}
      </td>
      <td className="section-sub">{localizeExitReason(rec.reason, isEn)}</td>
    </tr>
  );
}

export default function Execution() {
  const { data } = useData();
  const { demoMode, unknown } = useTrustState();
  const { isEn, t } = useLocale();
  const navigate = useNavigate();

  const [records, setRecords] = useState<ExecutionRecord[] | null>(null);
  const [execPage, setExecPage] = useState(0);
  const [showAllExec, setShowAllExec] = useState(false);
  const PAGE_SIZE = 10;
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [countText, setCountText] = useState('');
  const [rangeError, setRangeError] = useState(false);
  const [loadingRange, setLoadingRange] = useState(false);
  const invalidRange = !!startDate && !!endDate && startDate > endDate;

  // v1.2.0 Pillar 6A: Global MarketSpec Statutory Friction Calculator
  const [marketSpecs, setMarketSpecs] = useState<MarketSpecItem[]>([]);
  const [frMarket, setFrMarket] = useState('TWSE');
  const [frSide, setFrSide] = useState<'BUY' | 'SELL'>('BUY');
  const [frPrice, setFrPrice] = useState('262');
  const [frShares, setFrShares] = useState('1000');
  const [frIsEtf, setFrIsEtf] = useState(false);
  const [frIsMaker, setFrIsMaker] = useState(false);
  const [frQuote, setFrQuote] = useState<FrictionQuoteData | null>(null);
  const [frLoading, setFrLoading] = useState(false);
  const quoteRequest = useRef(0);
  const resetQuote = () => {
    quoteRequest.current++;
    setFrLoading(false);
    setFrQuote(null);
  };

  // v1.2.0 Pillar 6B: SHA-256 Hash-Chained OMS Audit Journal
  const [auditJournal, setAuditJournal] = useState<OmsAuditJournalData | null>(null);
  const [auditLoading, setAuditLoading] = useState(true);

  const loadAuditJournal = useCallback(async () => {
    setAuditLoading(true);
    const j = await api.omsAuditJournal(25);
    setAuditJournal(j);
    setAuditLoading(false);
  }, []);

  const runFrictionQuote = useCallback(async (
    mkt: string,
    side: 'BUY' | 'SELL',
    pxStr: string,
    shStr: string,
    isEtf: boolean,
    isMaker: boolean,
  ) => {
    const request = ++quoteRequest.current;
    setFrQuote(null);
    const px = Number(pxStr);
    const sh = Number(shStr);
    if (!Number.isFinite(px) || px <= 0 || !Number.isFinite(sh) || sh <= 0) return;
    setFrLoading(true);
    const q = await api.frictionQuote({
      market: mkt,
      side,
      price: px,
      shares: sh,
      is_etf: mkt === 'TWSE' && isEtf,
      is_maker: mkt === 'BINANCE_PERP' && isMaker,
    });
    if (request === quoteRequest.current) {
      setFrQuote(q);
      setFrLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAuditJournal();
    void (async () => {
      const specs = await api.marketSpecs();
      if (specs) setMarketSpecs(specs);
    })();
    void runFrictionQuote('TWSE', 'BUY', '262', '1000', false, false);
  }, [loadAuditJournal, runFrictionQuote]);

  const exec = records ?? data.execution;
  const netPnl = exec?.length && exec.every(r => r.pnl_net != null)
    ? exec.reduce((sum, r) => sum + (r.pnl_net ?? 0), 0) : null;
  const totalExecCount = exec?.length ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalExecCount / PAGE_SIZE));
  const safePage = Math.min(execPage, totalPages - 1);
  const visibleExec = useMemo(() => {
    if (!exec) return null;
    if (showAllExec || exec.length <= PAGE_SIZE) return exec;
    const startIdx = safePage * PAGE_SIZE;
    return exec.slice(startIdx, startIdx + PAGE_SIZE);
  }, [exec, showAllExec, safePage]);

  const loadFiltered = useCallback(async () => {
    setLoadingRange(true);
    const result = await api.execution(startDate || undefined, endDate || undefined);
    setLoadingRange(false);
    setRangeError(!result);
    if (!result) return;
    setRecords(result);
    setExecPage(0);
    const n = result?.length ?? 0;
    const rangeText =
      startDate && endDate
        ? `${startDate} ~ ${endDate}`
        : startDate
          ? t(`${startDate} 起`, `from ${startDate}`)
          : endDate
            ? t(`截至 ${endDate}`, `until ${endDate}`)
            : t('全部', 'All');
    setCountText(t(`顯示 ${n} 筆（${rangeText}）`, `Showing ${n} (${rangeText})`));
  }, [startDate, endDate, t]);

  const handleClear = useCallback(() => {
    setStartDate('');
    setEndDate('');
    setRangeError(false);
    setRecords(null);
    setExecPage(0);
    setCountText('');
  }, []);

  const totalCount =
    countText ||
    (data.execution
      ? t(`顯示 ${data.execution.length} 筆（全部）`, `Showing ${data.execution.length} (All)`)
      : '');

  const handleMarketPreset = (code: string) => {
    setFrMarket(code);
    if (code === 'TWSE') {
      setFrSide('BUY');
      setFrPrice('262');
      setFrShares('1000');
      void runFrictionQuote('TWSE', 'BUY', '262', '1000', frIsEtf, false);
    } else if (code === 'LSE') {
      setFrSide('BUY');
      setFrPrice('25');
      setFrShares('4000');
      void runFrictionQuote('LSE', 'BUY', '25', '4000', frIsEtf, false);
    } else if (code === 'US') {
      setFrSide('SELL');
      setFrPrice('200');
      setFrShares('500');
      void runFrictionQuote('US', 'SELL', '200', '500', false, false);
    } else {
      setFrSide('SELL');
      setFrPrice('50000');
      setFrShares('2');
      void runFrictionQuote('BINANCE_PERP', 'SELL', '50000', '2', false, frIsMaker);
    }
  };

  return (
    <div className="view execution-view">
      <SectionHead
        title={demoMode.isDemo ? t('歷史回測明細', 'Backtest ledger') : t('交易紀錄', 'Execution tracker')}
        sub={demoMode.isDemo ? t(
          '按進場日篩選。每列代表一筆平倉，含部分出場。淨損益已扣交易成本，與下方獨立的模擬帳戶分開計算。',
          'Filter by entry date. Each row is an exit, including partial closes. Net P&L includes costs. The paper account below is separate.',
        ) : t('依進場日查詢策略交易紀錄。', 'Review strategy trades by entry date.')}
      />

      <div className="card exec-filter-row">
        <span style={{ fontSize: 13, color: 'var(--text-mid)' }}>
          {t('日期篩選（含兩端）：', 'Date Range (inclusive):')}
        </span>
        <label>
          {t('從', 'From')}
          <input
            type="date" disabled={loadingRange}
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
          />
        </label>
        <label>
          {t('到', 'To')}
          <input
            type="date" disabled={loadingRange}
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />
        </label>
        <button className="btn-primary" style={{ padding: '6px 14px', fontSize: 12 }} disabled={invalidRange || loadingRange} onClick={loadFiltered}>
          {t('套用', 'Apply')}
        </button>
        <button className="btn-secondary" style={{ padding: '6px 14px', fontSize: 12 }} disabled={loadingRange} onClick={handleClear}>
          {t('清除', 'Clear')}
        </button>
        {exec && exec.length > 0 && (
          <button type="button" className="btn-secondary" onClick={() => downloadCsv('quantos-trades.csv', executionCsv(exec))}>
            {t('下載明細 CSV', 'Export trades CSV')}
          </button>
        )}
        {(invalidRange || rangeError) && <span role="alert" className="allocation-error">
          {invalidRange ? t('起日不可晚於迄日。', 'Start must precede or equal end.')
            : t('查詢失敗，仍顯示上次結果。', 'Filter failed. Still showing the previous results.')}
        </span>}
        <span className="exec-filter-count">{totalCount}</span>
        {netPnl != null && (
          <span className="mono exec-net">{t('所選淨損益', 'Selected net P&L')} NT$ {netPnl.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>
        )}
      </div>

      <div className="table-card trade-ledger" role="region" aria-label={t('交易明細', 'Trade records')} tabIndex={0}>
        <table>
          <thead>
            <tr>
              <th>{t('股號', 'Symbol')}</th>
              <th>{t('方向 / 週期', 'Side / Horizon')}</th>
              <th>{t('訊號日', 'Signal')}</th>
              <th>{t('進場日', 'Entered')}</th>
              <th>{t('出場日', 'Exited')}</th>
              <th>{t('股數', 'Shares')}</th>
              <th>{t('進場價', 'Entry')}</th>
              <th>{t('出場價', 'Exit')}</th>
              <th>{t('狀態 / 損益', 'Status / P&L')}</th>
              <th>{t('說明', 'Note')}</th>
            </tr>
          </thead>
          <tbody>
            {visibleExec && visibleExec.length > 0 ? (
              visibleExec.map((rec, i) => (
                <ExecutionRow
                  key={`${rec.stock_id}-${rec.date}-${i}`}
                  t={rec}
                  isEn={isEn}
                  tr={t}
                  onOpenChart={(code) => navigate(`/charts?symbol=${encodeURIComponent(code)}`)}
                />
              ))
            ) : (
              <tr>
                <td colSpan={10}>
                  {exec ? (
                    <EmptyState
                      icon="[EMPTY]"
                      title={t('近期無交易紀錄', 'No Recent Executions')}
                      description={t('查詢範圍內沒有交易紀錄。', 'No records in this date range.')}
                    />
                  ) : (
                    <div style={{ textAlign: 'center', color: 'var(--text-dim)', padding: '20px' }}>
                      {data.failedEndpoints.includes('execution')
                        ? t('無法讀取交易紀錄', 'Execution history unavailable')
                        : t('載入中...', 'Loading...')}
                    </div>
                  )}
                </td>
              </tr>
            )}
          </tbody>
        </table>
        {totalExecCount > PAGE_SIZE && (
          <div className="pagination-bar">
            <span>
              {showAllExec
                ? t(`已展開全部 ${totalExecCount} 筆交易`, `Showing all ${totalExecCount} executions`)
                : t(
                    `第 ${safePage * PAGE_SIZE + 1}–${Math.min(totalExecCount, (safePage + 1) * PAGE_SIZE)} 筆，共 ${totalExecCount} 筆`,
                    `Rows ${safePage * PAGE_SIZE + 1}–${Math.min(totalExecCount, (safePage + 1) * PAGE_SIZE)} of ${totalExecCount}`,
                  )}
            </span>
            <div className="pagination-actions">
              {!showAllExec && (
                <>
                  <button
                    type="button"
                    className="btn-secondary"
                    style={{ padding: '3px 9px', fontSize: 11, minBlockSize: 26 }}
                    disabled={safePage === 0}
                    onClick={() => setExecPage((p) => Math.max(0, p - 1))}
                  >
                    {t('上一頁', 'Prev')}
                  </button>
                  <span>{safePage + 1} / {totalPages}</span>
                  <button
                    type="button"
                    className="btn-secondary"
                    style={{ padding: '3px 9px', fontSize: 11, minBlockSize: 26 }}
                    disabled={safePage >= totalPages - 1}
                    onClick={() => setExecPage((p) => Math.min(totalPages - 1, p + 1))}
                  >
                    {t('下一頁', 'Next')}
                  </button>
                </>
              )}
              <button
                type="button"
                className="row-ghost-btn"
                onClick={() => setShowAllExec((v) => !v)}
              >
                {showAllExec ? t('改為分頁 (10 筆)', 'Paginate (10)') : t(`展開全部 (${totalExecCount})`, `Show All (${totalExecCount})`)}
              </button>
            </div>
          </div>
        )}
      </div>

      <details className="exec-help">
        <summary>{t('狀態說明', 'Legend & Status Rules')}</summary>
        <p>
          <span className="badge long">{t('多·短線', 'L·Short')}</span>
          {t('＝多頭倉位；', ' = Long position; ')}
          <span className="badge short">{t('空·短線', 'S·Short')}</span>
          {t('＝放空倉位；', ' = Short position; ')}
          <span className="exec-help-warn">{t('待進場', 'Pending')}</span>
          {t(
            '＝尚無進場成交紀錄。',
            ' = Awaiting an entry fill. ',
          )}
          <span className="exec-help-muted">{t('未平倉', 'Open')}</span>
          {t('＝已進場尚未觸發停損/停利；', ' = Active position; ')}
          <span className="exec-help-gain">{t('正值 %', '+%')}</span>
          {t('＝正報酬。', ' = Positive return. ')}
          <span className="exec-help-loss">{t('負值 %', '-%')}</span>
          {t('＝虧損（空單損益已反轉）。', ' = Negative return (short sign-adjusted).')}
        </p>
      </details>

      <OptimizerLab />
      {unknown ? <p className="kpi-note" role="status">
        {t('尚未確認行情來源，暫不計算配置。', 'Waiting for a verified data source before calculating weights.')}
      </p> : <AllocationStudy key={String(demoMode.isDemo)} demo={demoMode.isDemo} />}

      {/* v1.2.0 Pillars 6A & 6B: Global MarketSpec Friction + SHA-256 OMS Audit Journal */}
      <div className="grid grid-2" style={{ marginTop: 20, alignItems: 'start' }}>
        <Card>
          <div className="card-title">
            {t('全球市場法定摩擦試算 (MarketSpec Registry)', 'Global Statutory Friction Calculator (MarketSpec)')}
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
            {(marketSpecs.length > 0 ? marketSpecs.map((m) => m.code) : ['TWSE', 'LSE', 'US', 'BINANCE_PERP']).map((code) => (
              <button
                key={code}
                type="button"
                className={frMarket === code ? 'btn-primary' : 'btn-secondary'}
                style={{ padding: '4px 10px', fontSize: 11 }}
                onClick={() => handleMarketPreset(code)}
              >
                {code}
              </button>
            ))}
          </div>
          <div onChange={resetQuote} style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
            <select
              value={frSide}
              onChange={(e) => setFrSide(e.target.value as 'BUY' | 'SELL')}
              aria-label="Friction side"
            >
              <option value="BUY">BUY</option>
              <option value="SELL">SELL</option>
            </select>
            <input
              type="number"
              value={frPrice}
              onChange={(e) => setFrPrice(e.target.value)}
              style={{ width: 88 }}
              aria-label="Friction price"
            />
            <input
              type="number"
              value={frShares}
              onChange={(e) => setFrShares(e.target.value)}
              style={{ width: 88 }}
              aria-label="Friction shares"
            />
            {frMarket === 'TWSE' && (
              <label style={{ fontSize: 11, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <input type="checkbox" checked={frIsEtf} onChange={(e) => setFrIsEtf(e.target.checked)} />
                ETF
              </label>
            )}
            {frMarket === 'BINANCE_PERP' && (
              <label style={{ fontSize: 11, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <input type="checkbox" checked={frIsMaker} onChange={(e) => setFrIsMaker(e.target.checked)} />
                Maker
              </label>
            )}
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '4px 10px', fontSize: 11 }}
              disabled={frLoading}
              onClick={() => void runFrictionQuote(frMarket, frSide, frPrice, frShares, frIsEtf, frIsMaker)}
            >
              {frLoading ? '...' : t('試算', 'Quote')}
            </button>
          </div>
          {frQuote ? (
            <div>
              <div className="fresh-row">
                <span className="tbl">{t('名目成交金額', 'Notional')}</span>
                <span className="date mono">{frQuote.currency} {frQuote.notional.toLocaleString()}</span>
              </div>
              <div className="fresh-row">
                <span className="tbl">{t('手續費 (Commission)', 'Commission')}</span>
                <span className="date mono">{frQuote.currency} {frQuote.commission.toLocaleString()}</span>
              </div>
              <div className="fresh-row">
                <span className="tbl">{t('法定交易稅 / SDRT / 規費', 'Statutory Tax + Levy')}</span>
                <span className="date mono">
                  {frQuote.currency} {(frQuote.tax + frQuote.levy).toLocaleString()}
                  {frQuote.levy > 0 ? ` (levy ${frQuote.levy})` : ''}
                </span>
              </div>
              <div className="fresh-row">
                <span className="tbl">{t('法定摩擦成本 (bps) / 檔位', 'Statutory Drag / Tick')}</span>
                <span className="date mono ok" style={{ fontWeight: 700 }}>
                  {frQuote.statutory_bps.toFixed(2)} bps · tick {frQuote.tick_size}
                </span>
              </div>
              <div className="fresh-row">
                <span className="tbl">{t('含假設衝擊的總成本', 'Cost with modeled impact')}</span>
                <span className="date mono">
                  {frQuote.friction_bps != null ? `${frQuote.friction_bps.toFixed(2)} bps` : '--'}
                </span>
              </div>
              {frQuote.impact_assumptions && (
                <div className="kpi-note">
                  {t('市場衝擊試算假設日均量', 'Impact model assumes daily volume of')} {frQuote.impact_assumptions.adv_shares.toLocaleString()}
                  {t('，日波動率', ' and daily volatility of ')} {(100 * frQuote.impact_assumptions.daily_vol).toFixed(2)}%.
                </div>
              )}
            </div>
          ) : (
            <div className="kpi-note">{frLoading ? t('計算中…', 'Quoting…') : t('確認價格與數量後按試算。', 'Check the price and size, then request a quote.')}</div>
          )}
        </Card>

        <Card>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <div className="card-title" style={{ marginBottom: 0 }}>
              {t('OMS SHA-256 稽核紀錄', 'OMS SHA-256 audit journal')}
            </div>
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '3px 10px', fontSize: 11 }}
              onClick={() => void loadAuditJournal()}
              disabled={auditLoading}
            >
              {auditLoading ? '...' : t('驗鏈刷新', 'Verify')}
            </button>
          </div>
          {auditJournal ? (
            <>
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
                <span className={`badge ${auditJournal.chain_valid ? 'nominal' : 'alert'}`}>
                  {auditJournal.chain_valid ? 'CHAIN_VALID' : 'TAMPER_DETECTED'}
                </span>
                <span className="mono" style={{ fontSize: 11, color: 'var(--text-mid)' }}>
                  {auditJournal.verdict}
                </span>
              </div>
              <div className="fresh-row">
                <span className="tbl">{t('最新雜湊頭 (Head SHA-256)', 'Head Hash (SHA-256)')}</span>
                <span className="date mono">{(auditJournal.head_hash ?? '').slice(0, 20)}...</span>
              </div>
              <div className="fresh-row">
                <span className="tbl">{t('事件統計 (成交 / 拒單 / 撤單 / 斷頭)', 'Events (Fills / Rej / Cxl / Liq)')}</span>
                <span className="date mono">
                  {auditJournal.fills ?? 0} / {auditJournal.rejections ?? 0} / {auditJournal.cancellations ?? 0} /{' '}
                  {auditJournal.forced_liquidations ?? 0} ({t('總計', 'Total')} {auditJournal.total_events})
                </span>
              </div>
              {auditJournal.recent_events && auditJournal.recent_events.length > 0 && (
                <div className="table-card" style={{ marginTop: 10 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>{t('事件', 'Event')}</th>
                        <th>{t('標的', 'Symbol')}</th>
                        <th>{t('數量', 'Qty')}</th>
                        <th>Hash</th>
                      </tr>
                    </thead>
                    <tbody>
                      {auditJournal.recent_events.slice(-5).reverse().map((ev) => (
                        <tr key={ev.seq}>
                          <td className="mono">{ev.seq}</td>
                          <td className="mono" style={{ fontSize: 11 }}>{ev.event_type}</td>
                          <td className="ticker">{ev.symbol}</td>
                          <td className="mono">{ev.quantity}</td>
                          <td className="mono" style={{ fontSize: 11 }}>{(ev.entry_hash ?? '').slice(0, 10)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          ) : (
            <div className="kpi-note">
              {auditLoading
                ? t('驗證雜湊鏈中...', 'Verifying SHA-256 chain...')
                : t('無法讀取審計日誌', 'Audit journal unavailable')}
            </div>
          )}
        </Card>
      </div>

      {!unknown && !demoMode.isDemo && <SignalArchive />}
    </div>
  );
}
