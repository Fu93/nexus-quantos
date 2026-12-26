import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type * as echarts from 'echarts';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay, localizeExitReason, localizeSector } from '../i18n/localizeData';
import { api } from '../api/client';
import { Card, Kpi, SectionHead } from '../components/primitives';
import EChart from '../components/EChart';
import type {
  CryptoSignalsResponse,
  ExecutionRecord,
  FrictionQuoteData,
  MarketSpecItem,
  OmsAuditJournalData,
  PortfolioOptimizeResponse,
  UnifiedPortfolioResponse,
} from '../api/types';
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
  const dirLabel = isLong ? tr('多', 'L') : tr('空', 'S');
  const periodLabel =
    rec.period === 'long'
      ? tr('長線', 'Long')
      : rec.period === 'mid'
        ? tr('中線', 'Mid')
        : rec.period === 'short'
          ? tr('短線', 'Short')
          : '';
  const slipDisplay =
    rec.slip_pct === 'OPEN' || rec.slip_pct === '未平倉'
      ? tr('未平倉', 'Open')
      : rec.slip_pct;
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
          {tr('2K ↗', '2K ↗')}
        </button>
      </td>
      <td>
        <span className={`badge ${isLong ? 'long' : 'short'}`}>
          {dirLabel}
          {periodLabel ? `·${periodLabel}` : ''}
        </span>
      </td>
      <td className="mono">{rec.date}</td>
      <td className="mono price">{rec.price != null ? rec.price.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : '—'}</td>
      <td className="mono price">{rec.exec_price != null ? rec.exec_price.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : '—'}</td>
      <td className="mono" style={{ color: colorClass, fontWeight: 600 }}>
        {slipDisplay}
      </td>
      <td className="section-sub">{localizeExitReason(rec.reason, isEn)}</td>
    </tr>
  );
}

export default function Execution() {
  const { data } = useData();
  const { isEn, t } = useLocale();
  const navigate = useNavigate();

  const [records, setRecords] = useState<ExecutionRecord[] | null>(null);
  const [execPage, setExecPage] = useState(0);
  const [showAllExec, setShowAllExec] = useState(false);
  const PAGE_SIZE = 10;
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [countText, setCountText] = useState('');
  const [unified, setUnified] = useState<UnifiedPortfolioResponse | null>(null);
  const [cryptoSig, setCryptoSig] = useState<CryptoSignalsResponse | null>(null);
  const [crossLoading, setCrossLoading] = useState(true);

  // v1.2.0 Pillar 6C: Interactive BL / SLSQP vs HRP Portfolio Allocator Lab
  const [optSymbols, setOptSymbols] = useState('2330, 2454, 2317, 2382, 2603');
  const [optObjective, setOptObjective] = useState<'MAX_SHARPE' | 'MIN_VARIANCE' | 'RISK_PARITY' | 'HRP'>('MAX_SHARPE');
  const [optMaxSingle, setOptMaxSingle] = useState(0.40);
  const [optResult, setOptResult] = useState<PortfolioOptimizeResponse | null>(null);
  const [optError, setOptError] = useState<string | null>(null);
  const [optLoading, setOptLoading] = useState(false);

  // v1.2.0 Pillar 6A: Global MarketSpec Statutory Friction Calculator
  const [marketSpecs, setMarketSpecs] = useState<MarketSpecItem[]>([]);
  const [frMarket, setFrMarket] = useState('LSE');
  const [frSide, setFrSide] = useState<'BUY' | 'SELL'>('BUY');
  const [frPrice, setFrPrice] = useState('25');
  const [frShares, setFrShares] = useState('4000');
  const [frIsEtf, setFrIsEtf] = useState(false);
  const [frIsMaker, setFrIsMaker] = useState(false);
  const [frQuote, setFrQuote] = useState<FrictionQuoteData | null>(null);
  const [frLoading, setFrLoading] = useState(false);

  // v1.2.0 Pillar 6B: SHA-256 Hash-Chained OMS Audit Journal
  const [auditJournal, setAuditJournal] = useState<OmsAuditJournalData | null>(null);
  const [auditLoading, setAuditLoading] = useState(true);

  const loadCrossAsset = useCallback(async () => {
    setCrossLoading(true);
    const [uRes, cRes] = await Promise.all([
      api.unifiedPortfolio(),
      api.cryptoSignals(),
    ]);
    setUnified(uRes);
    setCryptoSig(cRes);
    setCrossLoading(false);
  }, []);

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
    const px = Number(pxStr);
    const sh = Number(shStr);
    if (!Number.isFinite(px) || px <= 0 || !Number.isFinite(sh) || sh <= 0) return;
    setFrLoading(true);
    const q = await api.frictionQuote({
      market: mkt,
      side,
      price: px,
      shares: sh,
      is_etf: isEtf,
      is_maker: isMaker,
    });
    setFrQuote(q);
    setFrLoading(false);
  }, []);

  const runOptimizer = useCallback(async () => {
    const syms = optSymbols
      .split(/[,\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (syms.length < 2) {
      setOptError(t('請至少輸入 2 檔標的代號', 'Enter at least 2 symbols'));
      return;
    }
    setOptLoading(true);
    setOptError(null);
    const res = await api.optimizePortfolio({
      symbols: syms,
      objective: optObjective,
      max_single_weight: optMaxSingle,
      max_sector_weight: 0.45,
    });
    setOptResult(res.data);
    setOptError(res.error ?? null);
    setOptLoading(false);
  }, [optSymbols, optObjective, optMaxSingle, t]);

  useEffect(() => {
    void loadCrossAsset();
    void loadAuditJournal();
    void (async () => {
      const specs = await api.marketSpecs();
      if (specs) setMarketSpecs(specs);
    })();
    void runFrictionQuote('LSE', 'BUY', '25', '4000', false, false);
  }, [loadCrossAsset, loadAuditJournal, runFrictionQuote]);

  const donutOption = useMemo<echarts.EChartsOption>(() => {
    const allocs = unified?.status === 'success' ? (unified.allocations ?? []) : [];
    return {
      backgroundColor: 'transparent',
      tooltip: { trigger: 'item', formatter: '{b}: {c}%' },
      legend: { show: false },
      series: [
        {
          type: 'pie',
          radius: ['48%', '78%'],
          avoidLabelOverlap: true,
          itemStyle: { borderRadius: 5, borderWidth: 2 },
          label: { show: false },
          data: allocs.map((a) => ({ name: a.name, value: a.weight_pct ?? 0 })),
        },
      ],
    };
  }, [unified]);

  const exec = records ?? data.execution;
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
    const result = await api.execution(startDate || undefined, endDate || undefined);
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
      setFrSide('SELL');
      setFrPrice('1000');
      setFrShares('1000');
      void runFrictionQuote('TWSE', 'SELL', '1000', '1000', frIsEtf, false);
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
    <div className="view">
      <SectionHead
        title={t('實單執行追蹤', 'Execution & Fill Tracker')}
        sub={t(
          'Paper Trade 模擬下單：訊號隔日 T+1 進場，自動記錄策略進出場與損益',
          'Paper-trade T+1 open execution tracker with statutory fees and realized PnL',
        )}
      />

      <div className="card exec-filter-row">
        <span style={{ fontSize: 13, color: 'var(--text-mid)' }}>
          {t('日期篩選（含兩端）：', 'Date Range (inclusive):')}
        </span>
        <label>
          {t('從', 'From')}
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
          />
        </label>
        <label>
          {t('到', 'To')}
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />
        </label>
        <button className="btn-primary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={loadFiltered}>
          {t('套用', 'Apply')}
        </button>
        <button className="btn-secondary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={handleClear}>
          {t('清除', 'Clear')}
        </button>
        <span className="exec-filter-count">{totalCount}</span>
      </div>

      <div className="table-card">
        <table>
          <thead>
            <tr>
              <th>{t('股號', 'Symbol')}</th>
              <th>{t('方向 / 週期', 'Side / Horizon')}</th>
              <th>{t('進場日', 'Entry Date')}</th>
              <th>{t('進場價', 'Entry')}</th>
              <th>{t('出場價', 'Exit')}</th>
              <th>{t('狀態 / 損益', 'Status / PnL')}</th>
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
                <td colSpan={7}>
                  {exec ? (
                    <EmptyState
                      icon="[EMPTY]"
                      title={t('近期無交易紀錄', 'No Recent Executions')}
                      description={t(
                        'paper_only 模式下無實際訂單，或管線尚未產生交易紀錄。',
                        'No executed orders recorded yet in paper-only mode.',
                      )}
                    />
                  ) : (
                    <div style={{ textAlign: 'center', color: 'var(--text-dim)', padding: '20px' }}>
                      {t('載入中...', 'Loading...')}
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
            '＝已達 T+1 但當日收盤價尚未寫入；',
            ' = T+1 reached, awaiting close print; ',
          )}
          <span className="exec-help-muted">{t('未平倉', 'Open')}</span>
          {t('＝已進場尚未觸發停損/停利；', ' = Active position; ')}
          <span className="exec-help-gain">{t('正值 %', '+%')}</span>
          {t('＝獲利；', ' = Realized gain; ')}
          <span className="exec-help-loss">{t('負值 %', '-%')}</span>
          {t('＝虧損（空單損益已反轉）。', ' = Realized loss (short sign-adjusted).')}
        </p>
      </details>

      {/* v1.2.0 Pillar 6C: Black-Litterman / SLSQP vs Hierarchical Risk Parity (HRP) Lab */}
      <div style={{ marginTop: 28 }}>
        <SectionHead
          title={t('組合優化實驗室：BL / SLSQP vs 階層風險平價 (HRP)', 'Portfolio Optimizer Lab: BL / SLSQP vs HRP')}
          sub={t(
            '串接 /api/terminal/optimize_portfolio，即時對照凸優化與 López de Prado (2016) HRP 權重、多元化比率與集中度 (HHI)',
            'Live /api/terminal/optimize_portfolio comparing convex allocation against Lopez de Prado (2016) HRP side-by-side',
          )}
        />
        <Card style={{ marginBottom: 16 }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <label style={{ fontSize: 12, color: 'var(--text-mid)' }}>
              {t('標的清單', 'Symbols')}
              <input
                type="text"
                value={optSymbols}
                onChange={(e) => setOptSymbols(e.target.value)}
                style={{ marginLeft: 6, width: 220 }}
                aria-label="Optimizer symbols"
              />
            </label>
            <label style={{ fontSize: 12, color: 'var(--text-mid)' }}>
              {t('目標函數', 'Objective')}
              <select
                value={optObjective}
                onChange={(e) =>
                  setOptObjective(e.target.value as 'MAX_SHARPE' | 'MIN_VARIANCE' | 'RISK_PARITY' | 'HRP')
                }
                style={{ marginLeft: 6 }}
                aria-label="Optimizer objective"
              >
                <option value="MAX_SHARPE">MAX_SHARPE (BL + SLSQP)</option>
                <option value="HRP">HRP (Hierarchical Risk Parity)</option>
                <option value="MIN_VARIANCE">MIN_VARIANCE</option>
                <option value="RISK_PARITY">RISK_PARITY (ERC)</option>
              </select>
            </label>
            <label style={{ fontSize: 12, color: 'var(--text-mid)' }}>
              {t('單檔上限', 'Max Weight')}
              <input
                type="number"
                min={0.1}
                max={1.0}
                step={0.05}
                value={optMaxSingle}
                onChange={(e) => setOptMaxSingle(Number(e.target.value) || 0.4)}
                style={{ marginLeft: 6, width: 72 }}
                aria-label="Max single weight"
              />
            </label>
            <button
              type="button"
              className="btn-primary"
              style={{ padding: '6px 14px', fontSize: 12 }}
              onClick={() => void runOptimizer()}
              disabled={optLoading}
            >
              {optLoading ? t('運算中...', 'Solving...') : t('執行 BL / HRP 對照', 'Run BL vs HRP')}
            </button>
          </div>

          {optError && (
            <div style={{ marginTop: 10, color: 'var(--crit)', fontSize: 12, fontFamily: 'var(--mono)' }}>
              [FAIL-CLOSED] {optError}
            </div>
          )}

          {optResult && (
            <div style={{ marginTop: 14 }}>
              <div className="grid grid-4" style={{ marginBottom: 12 }}>
                <div className="fresh-row">
                  <span className="tbl">{t('主求解器', 'Primary Solver')}</span>
                  <span className="date mono">{optResult.objective} ({optResult.solver ?? '--'})</span>
                </div>
                <div className="fresh-row">
                  <span className="tbl">{t('主組合波動 / 夏普', 'Primary Vol / Sharpe')}</span>
                  <span className="date mono">
                    {optResult.annual_volatility_pct ?? '--'}% / {optResult.sharpe_ratio ?? '--'}
                  </span>
                </div>
                <div className="fresh-row">
                  <span className="tbl">{t('HRP 波動 / 多元化比率', 'HRP Vol / Div Ratio')}</span>
                  <span className="date mono">
                    {optResult.hrp_comparison?.annual_volatility_pct ?? '--'}% /{' '}
                    {optResult.hrp_comparison?.diversification_ratio ?? '--'}x
                  </span>
                </div>
                <div className="fresh-row">
                  <span className="tbl">{t('HRP HHI / 有效檔數', 'HRP HHI / Eff. N')}</span>
                  <span className="date mono">
                    {optResult.hrp_comparison?.herfindahl_index ?? '--'} /{' '}
                    {optResult.hrp_comparison?.effective_n ?? '--'}
                  </span>
                </div>
              </div>
              <div className="table-card">
                <table>
                  <thead>
                    <tr>
                      <th>{t('標的', 'Symbol')}</th>
                      <th>{t('產業', 'Sector')}</th>
                      <th>{optResult.objective} (%)</th>
                      <th>HRP (%)</th>
                      <th>{t('權重差 (HRP - 主)', 'Delta (HRP - Primary)')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(optResult.weights).map(([sym, w]) => {
                      const hrpW = optResult.hrp_comparison?.weights?.[sym] ?? null;
                      const delta = hrpW != null ? (hrpW - w) * 100 : null;
                      return (
                        <tr key={sym}>
                          <td className="ticker">{sym}</td>
                          <td className="section-sub">{localizeSector(optResult.sector_map?.[sym], isEn)}</td>
                          <td className="mono">{(w * 100).toFixed(2)}%</td>
                          <td className="mono" style={{ fontWeight: 700 }}>
                            {hrpW != null ? `${(hrpW * 100).toFixed(2)}%` : '--'}
                          </td>
                          <td className="mono" style={{ color: delta != null && delta > 0 ? 'var(--ok)' : 'var(--text-mid)' }}>
                            {delta != null ? `${delta >= 0 ? '+' : ''}${delta.toFixed(2)}%` : '--'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {optResult.hrp_comparison?.ordered_symbols && (
                <div className="kpi-note mono" style={{ marginTop: 8 }}>
                  {t('HRP 準對角化分群順序', 'HRP Quasi-Diagonal Cluster Order')}:{' '}
                  {optResult.hrp_comparison.ordered_symbols.join(' -> ')}
                  {(optResult.cash_weight ?? 0) > 0
                    ? ` | ${t('現金緩衝', 'Cash Buffer')}: ${((optResult.cash_weight ?? 0) * 100).toFixed(2)}%`
                    : ''}
                </div>
              )}
            </div>
          )}
        </Card>
      </div>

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
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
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
                <span className="tbl">{t('含市場衝擊總摩擦', 'Total All-In Friction')}</span>
                <span className="date mono">
                  {frQuote.friction_bps != null ? `${frQuote.friction_bps.toFixed(2)} bps` : '--'}
                </span>
              </div>
            </div>
          ) : (
            <div className="kpi-note">{t('點擊市場按鈕試算法定稅費', 'Select a venue to quote statutory friction')}</div>
          )}
        </Card>

        <Card>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <div className="card-title" style={{ marginBottom: 0 }}>
              {t('OMS SHA-256 不可竄改審計日誌', 'OMS SHA-256 Hash-Chained Audit Journal')}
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

      {/* 跨資產 Black-Litterman 最佳配置 & 加密對沖訊號 */}
      <div style={{ marginTop: 28 }}>
        <SectionHead
          title={t('跨資產 Black-Litterman 配置 & 加密對沖訊號', 'Cross-Asset Black-Litterman & Crypto Hedge Signals')}
          sub={t(
            '台股多因子現貨與加密永續合約之貝葉斯最優權重邊界（Fail-Closed：未載入真實候選池前不顯示模擬權重）',
            'Bayesian optimal weights across TWSE equities and crypto perpetuals (Fail-Closed)',
          )}
          right={
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '5px 12px', fontSize: 12 }}
              onClick={() => void loadCrossAsset()}
              disabled={crossLoading}
            >
              {crossLoading ? t('更新中...', 'Updating...') : t('重新整理配置', 'Refresh Allocation')}
            </button>
          }
        />

        {(() => {
          const isOk = unified?.status === 'success';
          const s = isOk ? unified?.summary : null;
          const allocs = isOk ? (unified?.allocations ?? []) : [];
          const sigs = cryptoSig?.signals ?? [];
          const sigUnavailable =
            !cryptoSig ||
            (cryptoSig.status != null && cryptoSig.status !== 'success') ||
            !!cryptoSig.error;
          const sigReason =
            cryptoSig?.reason || cryptoSig?.error || t('端點無回應或資料不可用', 'Endpoint unavailable');

          return (
            <>
              <div className="grid grid-4" style={{ marginBottom: 18 }}>
                <Card title={t('跨資產投組夏普值 (Sharpe)', 'Cross-Asset Sharpe')}>
                  <Kpi
                    value={crossLoading ? '...' : s?.sharpe_ratio != null ? String(s.sharpe_ratio) : 'N/A'}
                    note={`${t('多元化比率', 'Div. Ratio')}: ${s?.diversification_ratio != null ? `${s.diversification_ratio}x` : '--'}`}
                  />
                </Card>
                <Card title={t('台股 Alpha 權重 (TWSE)', 'TWSE Alpha Weight')}>
                  <Kpi
                    value={
                      crossLoading
                        ? '...'
                        : s?.tw_equity_allocation_pct != null
                          ? `${s.tw_equity_allocation_pct}%`
                          : '--'
                    }
                    note={t('多因子漏斗精選標的', 'Multi-factor funnel picks')}
                  />
                </Card>
                <Card title={t('加密合約避險權重 (Crypto)', 'Crypto Hedge Weight')}>
                  <Kpi
                    value={
                      crossLoading
                        ? '...'
                        : s?.crypto_perp_allocation_pct != null
                          ? `${s.crypto_perp_allocation_pct}%`
                          : '--'
                    }
                    note={t('SMC 聰明錢結構對沖', 'SMC structural hedge')}
                  />
                </Card>
                <Card title={t('單日 95% CVaR 風控', 'Daily 95% CVaR')}>
                  <Kpi
                    value={
                      crossLoading
                        ? '...'
                        : s?.cvar_95_daily_pct != null
                          ? `${s.cvar_95_daily_pct}%`
                          : '--'
                    }
                    note={
                      isOk
                        ? t(`已配置 ${allocs.length} 檔標的`, `${allocs.length} assets allocated`)
                        : t('候選池未就緒 (Fail-Closed)', 'Candidate pool unavailable (Fail-Closed)')
                    }
                  />
                </Card>
              </div>

              <div className="grid grid-2" style={{ alignItems: 'start' }}>
                <div className="table-card">
                  <div className="card-title" style={{ padding: '16px 20px 12px', marginBottom: 0 }}>
                    {t('Black-Litterman 動態配置權重表', 'Black-Litterman Dynamic Allocation Table')}
                  </div>
                  <table>
                    <thead>
                      <tr>
                        <th>{t('類別', 'Class')}</th>
                        <th>{t('標的', 'Asset')}</th>
                        <th>{t('現價', 'Price')}</th>
                        <th>{t('量化評分', 'Score')}</th>
                        <th>{t('波動率', 'Vol')}</th>
                        <th>{t('最佳權重', 'Weight')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {crossLoading ? (
                        <tr>
                          <td colSpan={6} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 20 }}>
                            {t('載入 Black-Litterman 配置中...', 'Loading Black-Litterman allocation...')}
                          </td>
                        </tr>
                      ) : isOk && allocs.length > 0 ? (
                        allocs.map((a, idx) => (
                          <tr key={`${a.asset_id}-${idx}`}>
                            <td>
                              <span className={`badge ${a.asset_class === 'TW_EQUITY' ? 'long' : 'short'}`}>
                                {a.asset_class === 'TW_EQUITY' ? t('台股現貨', 'TW Equity') : t('加密合約', 'Crypto Perp')}
                              </span>
                            </td>
                            <td className="ticker">
                              {a.name}{' '}
                              <span className="section-sub" style={{ fontWeight: 400 }}>
                                {a.asset_id}
                              </span>
                            </td>
                            <td className="mono price">
                              {a.close_price != null && a.close_price > 0
                                ? a.close_price.toLocaleString()
                                : '--'}
                            </td>
                            <td className="mono">{a.score != null ? a.score : '--'}</td>
                            <td className="mono">
                              {a.volatility_pct != null ? `${a.volatility_pct}%` : '--'}
                            </td>
                            <td className="mono" style={{ fontWeight: 700 }}>
                              {a.weight_pct != null ? `${a.weight_pct}%` : '--'}
                            </td>
                          </tr>
                        ))
                      ) : (
                        <tr>
                          <td colSpan={6} style={{ padding: 16 }}>
                            <EmptyState
                              icon="[FAIL-CLOSED]"
                              title={t('尚無有效跨資產候選池', 'No Live Cross-Asset Candidate Pool')}
                              description={
                                unified?.message ||
                                t(
                                  '目前未取得真實跨資產候選池（DATA_UNAVAILABLE），不顯示模擬或等權重假配置。',
                                  'Live cross-asset pool unavailable (DATA_UNAVAILABLE); synthetic weights suppressed.',
                                )
                              }
                            />
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                  {isOk && allocs.length > 0 && (
                    <Card title={t('投組權重分佈 (Weight Distribution)', 'Portfolio Weight Distribution')}>
                      <EChart option={donutOption} height={220} />
                    </Card>
                  )}

                  <div className="table-card">
                    <div className="card-title" style={{ padding: '16px 20px 12px', marginBottom: 0 }}>
                      {t('即時加密合約訊號', 'Live Crypto Perp Signals')} (
                      {sigUnavailable ? t('不可用', 'Unavailable') : `${sigs.length}`})
                    </div>
                    <table>
                      <thead>
                        <tr>
                          <th>{t('標的', 'Symbol')}</th>
                          <th>{t('方向', 'Side')}</th>
                          <th>{t('價格', 'Price')}</th>
                          <th>{t('停損 / 停利', 'SL / TP')}</th>
                          <th>{t('資金費率', 'Funding')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {crossLoading ? (
                          <tr>
                            <td colSpan={5} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 16 }}>
                              {t('載入加密即時訊號中...', 'Loading live crypto signals...')}
                            </td>
                          </tr>
                        ) : sigUnavailable ? (
                          <tr>
                            <td colSpan={5} style={{ textAlign: 'center', color: 'var(--loss)', padding: 16, fontSize: 12 }}>
                              {t('加密訊號讀取失敗', 'Crypto signals unavailable')} — {sigReason}
                            </td>
                          </tr>
                        ) : sigs.length === 0 ? (
                          <tr>
                            <td colSpan={5} style={{ textAlign: 'center', color: 'var(--text-dim)', padding: 16, fontSize: 12 }}>
                              {t('目前無觸發中之加密合約訊號', 'No active crypto perp signals')}
                            </td>
                          </tr>
                        ) : (
                          sigs.slice(0, 8).map((cs, i) => (
                            <tr key={`${cs.symbol}-${i}`}>
                              <td className="ticker">{cs.symbol}</td>
                              <td>
                                <span className={`badge ${cs.side === 'LONG' ? 'long' : 'short'}`}>
                                  {cs.side}
                                </span>
                              </td>
                              <td className="mono price">{cs.price != null ? cs.price : '--'}</td>
                              <td className="mono" style={{ fontSize: 11 }}>
                                {cs.sl != null ? cs.sl : '--'} / {cs.tp != null ? cs.tp : '--'}
                              </td>
                              <td className="mono">
                                {cs.funding != null ? `${(Number(cs.funding) * 100).toFixed(4)}%` : '--'}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </>
          );
        })()}
      </div>
    </div>
  );
}
