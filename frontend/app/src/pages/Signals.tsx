import { useEffect, useId, useMemo, useState } from 'react';
import DemoPath from '../components/DemoPath';
import DecisionReview from '../components/DecisionReview';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useData, useTrustState } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { formatTickerDisplay, localizeTechReason } from '../i18n/localizeData';
import { SectionHead } from '../components/primitives';
import type { Signal, MACDCandidate } from '../api/types';
import { api } from '../api/client';
import EmptyState from '../components/EmptyState';

function ValuationBadge({ val, t }: { val?: string | null; t: (zh: string, en: string) => string }) {
  const raw = (val || '').trim();
  if (!raw) return <span className="val-badge" style={{ color: 'var(--text-dim)' }}>--</span>;
  const num = Number(raw);
  if (Number.isFinite(num)) {
    const color = num >= 60 ? 'var(--gain)' : num >= 40 ? 'var(--warn)' : 'var(--loss)';
    return (
      <span className="val-badge" style={{ color, border: `1px solid ${color}` }} title={t(`估值分數 ${num}`, `Valuation score ${num}`)}>
        {Math.round(num)}
      </span>
    );
  }
  const v = raw.toLowerCase();
  if (v === 'low') return <span className="val-badge" style={{ color: 'var(--gain)', border: '1px solid var(--gain)' }}>{t('低', 'L')}</span>;
  if (v === 'mid') return <span className="val-badge" style={{ color: 'var(--warn)', border: '1px solid var(--warn)' }}>{t('中', 'M')}</span>;
  if (v === 'high') return <span className="val-badge" style={{ color: 'var(--loss)', border: '1px solid var(--loss)' }}>{t('高', 'H')}</span>;
  const label = raw.charAt(0);
  return <span className="val-badge" style={{ color: 'var(--text-mid)', border: '1px solid var(--line)' }} title={raw}>{label}</span>;
}

function SignalRow({
  sig,
  expanded,
  onToggle,
  onOpenChart,
  isEn,
  t,
}: {
  sig: Signal;
  expanded: boolean;
  onToggle: () => void;
  onOpenChart: (code: string) => void;
  isEn: boolean;
  t: (zh: string, en: string) => string;
}) {
  // 2026-10-25: 缺值就是 unknown（null），不得以 70 / 0 / alpha 分數冒充。
  const conf =
    typeof sig.confidence_effective === 'number' && Number.isFinite(sig.confidence_effective)
      ? sig.confidence_effective
      : typeof sig.confidence === 'number' && Number.isFinite(sig.confidence)
        ? sig.confidence
        : null;
  // 優先使用後端正規化 direction ('LONG' | 'SHORT')；fallback 依生產掃描器語義 (+1=多, -1=空)
  const dirUpper = (sig.direction || '').toUpperCase();
  const direction =
    dirUpper === 'NEUTRAL' ? 'neutral' : dirUpper === 'LONG'
      ? 'long'
      : dirUpper === 'SHORT'
        ? 'short'
        : sig.short === -1
          ? 'short'
          : sig.short === 1
            ? 'long'
            : null;
  const details = sig.signal_details || {};
  // 缺分數就是未知：不得用 75（或 0 / alpha 分數）冒充真分數。
  const detailId = useId();
  const basis = sig.score_basis;
  const basisLabel = basis === 'REVENUE_AND_EPS' ? t('營收年增率及單季 EPS', 'Revenue growth and quarterly EPS')
    : basis === 'REVENUE' ? t('營收年增率', 'Revenue growth')
    : basis === 'EPS' ? t('單季 EPS', 'Quarterly EPS')
    : basis === 'MODEL_ONLY' ? t('未取得營收年增率及單季 EPS', 'Revenue growth and quarterly EPS unavailable')
    : null;
  const turnover = typeof sig.avg_turnover === 'number' && Number.isFinite(sig.avg_turnover) && sig.avg_turnover >= 0
    ? sig.avg_turnover.toLocaleString('en-US', { maximumFractionDigits: 0 }) : null;
  const turnoverLabel = sig.turnover_basis === 'CLOSE_TIMES_SHARES'
    ? t('按每日收盤價 × 成交股數估算', 'Estimated from daily close × shares traded')
    : sig.turnover_basis === 'REPORTED_TURNOVER' ? t('每日公布成交金額', 'Reported daily amounts') : null;
  const fundScore =
    basis !== 'MODEL_ONLY' && typeof sig.fund_score === 'number' && Number.isFinite(sig.fund_score)
      ? sig.fund_score
      : null;
  const techScore =
    typeof details.tech_score === 'number' && Number.isFinite(details.tech_score)
      ? details.tech_score
      : null;
  const supertrend =
    details.supertrend_dir == null
      ? t('未取得', 'N/A')
      : details.supertrend_dir === 1
        ? t('多頭', 'Bullish')
        : details.supertrend_dir === -1
          ? t('空頭', 'Bearish')
          : t('盤整', 'Range');
  const disp = formatTickerDisplay(sig.stock_id, isEn);
  const name = disp.name || (!isEn && sig.stock_name !== disp.code ? sig.stock_name : '');
  const techReason = localizeTechReason(sig.tech_reason, isEn) || t('無特別型態', 'No special pattern');
  const isML = details.ml_enhanced;

  return (
    <>
      <tr className={expanded ? 'expanded' : ''} onClick={onToggle}>
        <td>
          <button
            type="button"
            className="ticker signal-toggle"
            aria-expanded={expanded}
            aria-controls={detailId}
            aria-label={t(`查看 ${disp.code} 訊號依據`, `Evidence for ${disp.code}`)}
          >
            <span className="signal-chevron" aria-hidden="true">›</span>
            <span>{disp.code}{name && <span className="ticker-inline-name">{name}</span>}</span>
          </button>
        </td>
        <td className="price mono">{details.close ? details.close.toLocaleString() : '—'}</td>
        <td>
          <div className="conf-wrap">
            <div className="conf-track">
              {conf != null && <div className="conf-fill" style={{ width: `${conf}%` }} />}
            </div>
            <span className="conf-val mono">{conf != null ? conf.toFixed(1) : t('未取得', 'N/A')}</span>
          </div>
        </td>
        <td>
          <ValuationBadge val={sig.valuation_position} t={t} />
        </td>
        <td>
          {direction === null || direction === 'neutral' ? (
            <span className="badge" style={{ color: 'var(--text-dim)' }}>
              {direction === 'neutral' ? t('中立', 'Neutral') : t('未取得', 'N/A')}
            </span>
          ) : (
            <span className={`badge${direction === 'long' ? ' long' : ' short'}`}>
              {direction === 'long' ? t('多', 'L') : t('空', 'S')}
            </span>
          )}
        </td>
      </tr>
      <tr id={detailId} className={`detail-row${expanded ? ' expanded' : ''}`} hidden={!expanded}>
        <td colSpan={5}>
          <div className="detail-panel">
              <div className="factor-list">
                <div className="factor-row">
                  <span className="factor-label wide">{t('基本面分數', 'Fundamental Score')}</span>
                  <div className="factor-track">
                    {fundScore != null && (
                      <div className="factor-fill" style={{ width: `${Math.min(100, Math.max(0, fundScore))}%` }} />
                    )}
                  </div>
                  <span className="factor-val">{fundScore != null ? fundScore.toFixed(1) : t('未取得', 'N/A')}</span>
                </div>
                <div className="factor-row">
                  <span className="factor-label wide">{basisLabel ? t('技術加分（上限 7.5）', 'Technical bonus / 7.5') : t('技術面分數', 'Technical score')}</span>
                  <div className="factor-track">
                    {techScore != null && (
                      <div className="factor-fill" style={{ width: `${Math.min(100, Math.max(0, techScore) * 100 / (basisLabel ? 7.5 : 100))}%` }} />
                    )}
                  </div>
                  <span className="factor-val">{techScore != null ? techScore.toFixed(1) : t('未取得', 'N/A')}</span>
                </div>
                <div className="factor-row text-row">
                  <span className="factor-label">{t('超級趨勢 (SuperTrend)', 'SuperTrend')}</span>
                  <span className="factor-desc">{supertrend}</span>
                </div>
                <div className="factor-row text-row">
                  <span className="factor-label">{t('技術面特徵', 'Technical Pattern')}</span>
                  <span className="factor-desc">{techReason}</span>
                </div>
                <div className="factor-row text-row">
                  <span className="factor-label">{t('模型引擎', 'Scoring Engine')}</span>
                  <span className="factor-engine">{isML == null ? t('未取得', 'N/A') : isML ? t('機器學習調整', 'ML adjusted') : t('固定規則', 'Rules')}</span>
                </div>
                <div className="factor-row text-row small-valuation">
                  <span className="factor-label">{t('估值', 'Valuation')}</span>
                  <ValuationBadge val={sig.valuation_position} t={t} />
                </div>
              </div>
              <div className="waterfall">
                <div className="wf-total wf-total--flush">
                  <span>{t('綜合信心指數', 'Composite confidence')}</span>
                  <span className="dynamic-score">{conf != null ? conf.toFixed(1) : t('未取得', 'N/A')}</span>
                </div>
                <p className="signal-note">{t('信心值用於排序，無法直接推算勝率。', 'Confidence ranks candidates. It does not predict a win rate.')}</p>
                {basisLabel && (
                  <dl className="signal-inputs">
                    {typeof sig.score === 'number' && Number.isFinite(sig.score) && (
                      <div><dt>{t('模型分數', 'Model score')}</dt><dd>{sig.score.toFixed(1)}</dd></div>
                    )}
                    <div><dt>{t('財務依據', 'Financial inputs')}</dt><dd>{basisLabel}</dd></div>
                    {turnover && turnoverLabel && (
                      <div>
                        <dt>{t('20 日均成交額', '20-day mean turnover')}</dt>
                        <dd>NT${turnover}<small>{turnoverLabel}</small></dd>
                      </div>
                    )}
                  </dl>
                )}
                <div className="signal-chart-link">
                  <button
                    type="button"
                    className="row-ghost-btn"
                    onClick={(e) => {
                      e.stopPropagation();
                      const cleanCode = sig.stock_id.trim().split(/\s+/)[0];
                      onOpenChart(cleanCode);
                    }}
                  >
                    {t(`查看 ${disp.code} 走勢 ↗`, `Chart ${disp.code} ↗`)}
                  </button>
                </div>
              </div>
            </div>
          </td>
        </tr>
    </>
  );
}

export default function Signals() {
  const { data } = useData();
  const { demoMode } = useTrustState();
  const { isEn, t } = useLocale();
  const navigate = useNavigate();
  const [expanded, setExpanded] = useState<string | null>(null);
  const [params] = useSearchParams();
  const [search, setSearch] = useState(() => params.get('symbol') ?? '');
  const [sortField, setSortField] = useState<'stock_id' | 'close' | 'confidence' | 'valuation' | 'direction'>('confidence');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');
  const [orderModal, setOrderModal] = useState<{
    code: string;
    symbol: string;
    price: number;
    shares: number;
    stop: number;
  } | null>(null);
  const [orderSubmitting, setOrderSubmitting] = useState(false);
  const [orderStatus, setOrderStatus] = useState<string | null>(null);

  useEffect(() => {
    if (!orderModal) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !orderSubmitting) setOrderModal(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [orderModal, orderSubmitting]);

  const signals = data.signals;
  const meta = data.signalsMeta;
  const isStale = !!meta?.is_stale;
  const signalsFailed = data.failedEndpoints.includes('signals');
  const scanTimedOut = !!meta?.timed_out;
  const scanFailed = !!meta?.scan_failed;
  const skipped = !!meta?.scan_skipped;
  const scanUnavailable = scanTimedOut || scanFailed || skipped;
  const scanReason = meta?.reason || meta?.error || null;
  const scanLabel = skipped
    ? (scanFailed ? t('掃描紀錄損壞', 'Unreadable scan') : t('尚無掃描紀錄', 'No saved scan'))
    : scanTimedOut ? t('掃描逾時', 'Scan Timed Out') : scanFailed ? t('掃描失敗', 'Scan Failed') : null;
  const scanTitle = scanLabel ?? t('掃描失敗', 'Scan Failed');
  const scanDescription = skipped
    ? (scanFailed
        ? t('請核對已存的掃描檔案。', 'Check the saved scan file.')
        : meta?.reason === 'NO_SAVED_SCAN'
          ? t('請到控制中心執行選股流程，完成後重新讀取。', 'Run the pipeline in System Ops, then refresh this page.')
          : t('離線模式只讀取已存的掃描。回到總覽可查看日線或開啟歷史示範。', 'Offline mode reads saved scans. Go to Overview to inspect prices or start a historical demo.'))
    : `${scanReason || (scanTimedOut ? t('掃描超過時限未完成', 'Scan timed out') : t('掃描過程發生錯誤', 'Scan error'))}. ${t('這不是「今日無訊號」。', 'This does not mean zero signals.')}`;
  const hasSignals = !!signals && signals.length > 0;
  const signalsUnavailable = signals === null && (signalsFailed || scanUnavailable);
  const srcLabel = scanLabel
    ? `${scanLabel}${hasSignals ? t(' · 顯示上次資料', ' · showing prior scan') : ''}`
    : signalsUnavailable
      ? t('資料來源未取得', 'Data source unavailable')
      : signals === null
        ? t('載入中', 'Loading')
        : signalsFailed
          ? t('資料更新失敗 · 顯示上次資料', 'Refresh failed · showing cached')
          : meta && meta.source === 'cache'
            ? `${t('掃描日', 'Scan')} ${meta.scan_date || 'N/A'}${demoMode.isDemo ? t(' · 歷史快照', ' · historical snapshot') : isStale ? t(' · 備援舊資料', ' · stale cache') : t(' · 最新', ' · latest')}`
            : t('即時掃描', 'Live Scan');

  // 排序 + 搜尋後的訊號列表
  const visibleSignals = useMemo(() => {
    if (!signals) return signals;
    let list = [...signals];
    // 搜尋：股票代碼
    const q = search.trim().toLowerCase();
    if (q) list = list.filter((s) => {
      const { name } = formatTickerDisplay(s.stock_id, isEn);
      return [s.stock_id, s.stock_name, name].some((part) => part?.toLowerCase().includes(q));
    });
    // 排序
    const dir = sortDir === 'asc' ? 1 : -1;
    const keyOf = (s: Signal): number | string | null => {
      switch (sortField) {
        case 'stock_id': return s.stock_id;
        case 'close': return s.signal_details?.close ?? null;
        case 'confidence': return s.confidence_effective ?? s.confidence ?? null;
        case 'valuation': {
          const value = s.valuation_position?.trim().toLowerCase();
          if (!value) return null;
          if (value === 'high') return 100;
          if (value === 'mid') return 50;
          if (value === 'low') return 0;
          return Number.isFinite(Number(value)) ? Number(value) : null;
        }
        case 'direction': {
          const du = (s.direction || '').toUpperCase();
          if (du === 'LONG') return 1;
          if (du === 'SHORT') return -1;
          if (du === 'NEUTRAL') return 0;
          return s.short ?? null;
        }
      }
    };
    list.sort((a, b) => {
      const va = keyOf(a), vb = keyOf(b);
      // 未知（null）永遠排在最後，不得被當成 0 參與排序。
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      if (typeof va === 'string' && typeof vb === 'string') return va.localeCompare(vb) * dir;
      return ((va as number) - (vb as number)) * dir;
    });
    return list;
  }, [signals, search, sortField, sortDir, isEn]);

  const toggleSort = (field: typeof sortField) => {
    if (sortField === field) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortField(field);
      setSortDir('desc');
    }
  };

  const columns = {
    stock_id: t('股票', 'Symbol'),
    close: t('收盤價', 'Close'),
    confidence: t('信心值', 'Confidence'),
    valuation: t('估值', 'Valuation'),
    direction: t('方向', 'Side'),
  };
  const order = sortDir === 'asc' ? t('升序', 'ascending') : t('降序', 'descending');
  const sortHeader = (field: typeof sortField) => (
    <th scope="col" key={field} className="sortable"
      aria-sort={sortField === field ? (sortDir === 'asc' ? 'ascending' : 'descending') : undefined}>
      <button type="button" onClick={() => toggleSort(field)}>
        {columns[field]}<span aria-hidden="true">{sortField === field ? (sortDir === 'asc' ? '▲' : '▼') : '⇅'}</span>
      </button>
    </th>
  );

  const [macdList, setMacdList] = useState<MACDCandidate[]>([]);
  const [macdIssue, setMacdIssue] = useState<{ status: string; reason: string } | null>(null);

  useEffect(() => {
    let mounted = true;
    if (demoMode.isDemo) return;
    api.macdCandidatesEnvelope('SIGNAL_PENDING')
      .then((res) => {
        if (!mounted) return;
        if (Array.isArray(res.data)) {
          setMacdList(res.data);
        }
        // 2026-10-21: 後端明確回報掃描失敗/宇宙為空時，不得只剩空陣列。
        if (res.status && res.status !== 'success') {
          const meta = res.meta ?? {};
          const reason = String(meta.reason ?? meta.error ?? '');
          setMacdIssue({ status: res.status, reason });
        } else {
          setMacdIssue(null);
        }
      })
      .catch(() => {});
    return () => { mounted = false; };
  }, [demoMode.isDemo]);

  const report = data.performance;
  if (demoMode.isDemo && report?.review && report.run_id && signals?.length === 0 &&
      !scanUnavailable && !signalsFailed && !data.failedEndpoints.includes('performance') &&
      report.review.sessions.at(-1)?.date === meta?.scan_date) {
    return <DecisionReview key={report.run_id} review={report.review} run={report.run_id} />;
  }

  return (
    <div className="view">
      <DemoPath step="signals" />
      <SectionHead
        title={demoMode.isDemo ? t('歷史候選訊號', 'Historical candidates') : t('選股結果', 'Stock screen')}
        sub={hasSignals ? `${columns[sortField]} ${order} · ${srcLabel}` : srcLabel}
        right={
          <span className="section-sub mono">
            {scanLabel ?? (signals ? t(`${signals.length} 檔選股`, `${signals.length} picks`) : signalsUnavailable ? t('資料不可用', 'Unavailable') : '...')}
          </span>
        }
        stale={isStale && !demoMode.isDemo}
      />

      {!demoMode.isDemo && meta?.has_screen && !scanUnavailable && !signalsFailed && (
        <a className="text-link-btn" href={`/decision?summary=1&lang=${isEn ? 'en' : 'zh-TW'}`}>
          {t('核對篩選過程與未入選原因', 'Review screening steps and exclusions')} →
        </a>
      )}

      {scanUnavailable && hasSignals && (
        <div className="stale-banner" role="alert" style={{ borderColor: 'var(--loss)' }}>
          <div>
            <strong>{scanTitle}</strong> — {scanReason || t('本次掃描未完成', 'Scan incomplete')}.{' '}
            {t('目前顯示的是上一次成功取得的訊號，不代表本次掃描結果。', 'Showing last successful scan cache.')}
          </div>
        </div>
      )}

      {macdIssue && (
        <div className="stale-banner" role="alert" style={{ borderColor: 'var(--loss)', marginBottom: '1rem' }}>
          <div>
            <strong>{t('MACD 雷達不可用', 'MACD Radar Unavailable')}</strong> — {macdIssue.reason || macdIssue.status}.{' '}
            {t('這不是「目前沒有待突破候選」。', 'This does not mean zero pending setups.')}
          </div>
        </div>
      )}

      {/* ── MACD 規格策略：關鍵 K 線待突破雷達卡片 ── */}
      {macdList && macdList.length > 0 && (
        <div className="card" style={{ marginBottom: '1.25rem', border: '1px solid var(--line)', background: 'var(--bg-raised)', padding: '1rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.75rem', flexWrap: 'wrap', gap: '0.5rem' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <span style={{ display: 'inline-block', width: '7px', height: '7px', borderRadius: '50%', background: 'var(--brand)' }} />
              <strong style={{ fontSize: '0.95rem', letterSpacing: '0.05em' }}>
                {t('MACD 關鍵 K 線待突破雷達 (SIGNAL_PENDING)', 'MACD Key-Bar Breakout Radar (SIGNAL_PENDING)')}
              </strong>
            </div>
            <span className="mono" style={{ fontSize: '0.8rem', color: 'var(--text-dim)' }}>
              {t(
                `全市場共 ${macdList.length} 檔蓄勢標的 · 依 0.5% 風險預算精確換算零股`,
                `${macdList.length} pending setups · Odd-lot sized at 0.5% risk cap`,
              )}
            </span>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: '0.85rem' }}>
            {macdList.map((m) => {
              // 依 100 萬帳戶淨值與 0.5% 硬風險預算 (5,000 元) 精確計算零股股數，並受 20% 單一標的硬上限約束 (20 萬元)
              const entry = Number(m.entry_trigger || m.current_close || 0);
              const stop = Number(m.stop_price || 0);
              const riskDist = Math.max(0.1, Math.abs(entry - stop));
              const maxPositionNotional = 200000; // 20% cap on 1M account
              const maxSharesByCap = entry > 0 ? Math.floor(maxPositionNotional / entry) : 0;
              const sharesByRisk = riskDist > 0 ? Math.floor(5000 / riskDist) : 0;
              const suggestedShares = Math.min(sharesByRisk, maxSharesByCap);
              const tp1 = m.tp1_1_5r || (riskDist > 0 ? Number((entry + 1.5 * riskDist).toFixed(2)) : undefined);
              const tp2 = m.tp2_2_5r || (riskDist > 0 ? Number((entry + 2.5 * riskDist).toFixed(2)) : undefined);

              return (
                <div
                  key={m.code || m.symbol}
                  style={{
                    padding: '0.85rem',
                    borderRadius: '6px',
                    background: 'var(--bg-panel)',
                    border: '1px solid var(--line)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '0.45rem'
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
                    <span style={{ fontWeight: 600, fontSize: '1rem', color: 'var(--text-bright)' }}>{m.symbol}</span>
                    <span className="mono" style={{ fontSize: '0.85rem', color: 'var(--text-bright)' }}>
                      {t('現價', 'Last')} <strong>{m.current_close}</strong>
                    </span>
                  </div>

                  {/* 關鍵K高低點區間 */}
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', background: 'var(--bg-raised)', border: '1px solid var(--line-soft)', padding: '4px 8px', borderRadius: '4px' }}>
                    <span>{t('關鍵K低', 'Key Low')}: <strong className="mono" style={{ color: 'var(--text-dim)' }}>{m.key_low}</strong></span>
                    <span>{t('關鍵K高', 'Key High')}: <strong className="mono" style={{ color: 'var(--sys-nominal)' }}>{m.key_high || m.entry_trigger}</strong></span>
                    {m.atr && <span>ATR: <strong className="mono">{m.atr}</strong></span>}
                  </div>

                  {/* 觸發價與防守價 */}
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.85rem' }}>
                    <span style={{ color: 'var(--brand)' }}>{t('攻擊觸發', 'Trigger')}: <strong className="mono">{m.entry_trigger}</strong></span>
                    <span style={{ color: 'var(--sys-alert)' }}>{t('防守停損', 'Stop Loss')}: <strong className="mono">{m.stop_price}</strong></span>
                  </div>

                  {/* 1.5R 與 2.5R 階梯出場 */}
                  {(tp1 || tp2) && (
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.78rem', color: 'var(--text-dim)' }}>
                      {tp1 && <span>TP1 (1.5R): <strong className="mono" style={{ color: 'var(--gain)' }}>{tp1}</strong></span>}
                      {tp2 && <span>TP2 (2.5R): <strong className="mono" style={{ color: 'var(--gain)' }}>{tp2}</strong></span>}
                    </div>
                  )}

                  {/* 零股部位尺寸建議 */}
                  <div style={{ fontSize: '0.8rem', color: 'var(--sys-nominal)', borderTop: '1px solid var(--line-soft)', paddingTop: '5px', display: 'flex', justifyContent: 'space-between' }}>
                    <span>{t('建議部位 (0.5% 風險):', 'Suggested Size (0.5% Risk):')}</span>
                    <strong className="mono">
                      {suggestedShares > 0
                        ? `${suggestedShares.toLocaleString()} ${t('股', 'sh')}`
                        : t('風控阻擋', 'Risk Blocked')}
                    </strong>
                  </div>

                  {/* 策略標籤與一鍵委託按鈕 */}
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '0.2rem', gap: '0.5rem' }}>
                    <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                      {m.active_strategies.map((st) => (
                        <span
                          key={st}
                          className="badge nominal"
                          style={{ fontSize: '0.68rem' }}
                        >
                          {st.replace('_V1', '')}
                        </span>
                      ))}
                    </div>
                    <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
                      <button
                        type="button"
                        className="row-ghost-btn"
                        onClick={() => navigate(`/charts?symbol=${encodeURIComponent(m.code || m.symbol.split(' ')[0])}`)}
                      >
                        {t('2K ↗', '2K ↗')}
                      </button>
                      {suggestedShares > 0 && (
                        <button
                          type="button"
                          className="btn-primary"
                          onClick={() => {
                            setOrderStatus(null);
                            setOrderModal({
                              code: m.code || m.symbol.split(' ')[0],
                              symbol: m.symbol,
                              price: entry,
                              shares: suggestedShares,
                              stop: stop,
                            });
                          }}
                          style={{ fontSize: '0.74rem', padding: '3px 9px', minBlockSize: '26px' }}
                        >
                          {t('一鍵轉委託', 'Stage Order')}
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* ── 委託確認抽屜 / Modal ── */}
      {orderModal && (
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(0, 0, 0, 0.75)',
            zIndex: 9999,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '1rem',
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            style={{
              background: 'var(--bg-raised)',
              border: '1px solid var(--accent)',
              borderRadius: '8px',
              padding: '1.5rem',
              maxWidth: '420px',
              width: '100%',
              boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.5)',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
              <h3 style={{ margin: 0, fontSize: '1.1rem', color: 'var(--text-bright)' }}>
                {t('委託確認 (EMS 零股預先風控)', 'Order Confirmation (EMS Pre-Trade Gate)')}
              </h3>
              <button
                type="button"
                onClick={() => setOrderModal(null)}
                aria-label={t('關閉', 'Close')}
                style={{ background: 'none', border: 'none', color: 'var(--text-dim)', cursor: 'pointer', fontSize: '1.2rem' }}
              >
                ✕
              </button>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem', fontSize: '0.88rem', marginBottom: '1.25rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--text-dim)' }}>{t('標的：', 'Symbol:')}</span>
                <strong className="mono">{orderModal.symbol} ({orderModal.code})</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--text-dim)' }}>{t('買進觸發價 (LMT)：', 'Limit Entry Price:')}</span>
                <strong className="mono" style={{ color: 'var(--brand)' }}>{orderModal.price} {t('元', 'TWD')}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--text-dim)' }}>{t('防守停損價：', 'Stop Loss:')}</span>
                <strong className="mono" style={{ color: 'var(--sys-alert)' }}>{orderModal.stop} {t('元', 'TWD')}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--text-dim)' }}>{t('預算部位 (0.5% 風險)：', 'Position Size (0.5% Risk):')}</span>
                <strong className="mono" style={{ color: 'var(--sys-nominal)' }}>{orderModal.shares.toLocaleString()} {t('股', 'sh')}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--text-dim)' }}>{t('預估名目金額：', 'Estimated Notional:')}</span>
                <strong className="mono">{(orderModal.price * orderModal.shares).toLocaleString()} {t('元', 'TWD')}</strong>
              </div>
            </div>

            {orderStatus && (
              <div
                style={{
                  padding: '0.5rem',
                  borderRadius: '4px',
                  marginBottom: '1rem',
                  fontSize: '0.85rem',
                  background: (orderStatus.includes('成功') || orderStatus.includes('Submitted')) ? 'var(--ok-bg)' : 'var(--bad-bg)',
                  color: (orderStatus.includes('成功') || orderStatus.includes('Submitted')) ? 'var(--ok)' : 'var(--crit)',
                }}
              >
                {orderStatus}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.75rem' }}>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => setOrderModal(null)}
                disabled={orderSubmitting}
                style={{ padding: '6px 12px', fontSize: '0.85rem' }}
              >
                {t('取消', 'Cancel')}
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={orderSubmitting}
                onClick={async () => {
                  setOrderSubmitting(true);
                  setOrderStatus(null);
                  try {
                    const res = await api.submitOrder({
                      code: orderModal.code,
                      action: 'BUY',
                      price: orderModal.price,
                      shares: orderModal.shares,
                      order_type: 'LMT',
                    });
                    const okStatuses = new Set(['SUCCESS', 'FILLED', 'SUBMITTED', 'PARTIALLY_FILLED']);
                    if (res && okStatuses.has(String(res.status || '').toUpperCase())) {
                      setOrderStatus(
                        t(
                          `委託送出成功 (${res.status})！單號: ${res.order_id || 'OK'}`,
                          `Order Submitted (${res.status})! ID: ${res.order_id || 'OK'}`,
                        ),
                      );
                      setTimeout(() => setOrderModal(null), 1800);
                    } else {
                      const errDetail = (res as Record<string, unknown> | null)?.error_reason || res?.detail || t('未知錯誤', 'Unknown error');
                      setOrderStatus(t(`委託失敗: ${String(errDetail)}`, `Order Rejected: ${String(errDetail)}`));
                    }
                  } catch (e: any) {
                    setOrderStatus(t(`通訊錯誤: ${e.message || String(e)}`, `Transport error: ${e.message || String(e)}`));
                  } finally {
                    setOrderSubmitting(false);
                  }
                }}
                style={{
                  padding: '6px 16px',
                  fontSize: '0.85rem',
                }}
              >
                {orderSubmitting ? t('送單中...', 'Submitting...') : t('確認委託', 'Confirm Order')}
              </button>
            </div>
          </div>
        </div>
      )}

      {isStale && !demoMode.isDemo && (
        <div className="stale-banner">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
            <line x1="12" y1="9" x2="12" y2="13" />
            <line x1="12" y1="17" x2="12.01" y2="17" />
          </svg>
          <div>
            <strong>{t('資料可能過時', 'Potentially Stale Data')}</strong> —{' '}
            {t('掃描日為', 'The scan is dated')}{' '}
            <span className="stale-scan-date">{meta?.scan_date || '--'}</span>
            {t('，之後的訊號尚未更新。', '. Newer signals are unavailable.')}
          </div>
        </div>
      )}

      <div className="table-card signal-sheet">
        <div className="signals-toolbar">
          <input
            type="text"
            className="signals-search"
            placeholder={t('搜尋代碼或名稱', 'Search by symbol or name')}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            aria-label={t('搜尋代碼或名稱', 'Search by symbol or name')}
          />
          <span className="signals-count mono">
            {visibleSignals ? t(`${visibleSignals.length} 檔`, `${visibleSignals.length} items`) : ''}
          </span>
        </div>
        <table aria-label={t('選股結果', 'Screen results')}>
          <thead>
            <tr>{(Object.keys(columns) as Array<keyof typeof columns>).map(sortHeader)}</tr>
          </thead>
          <tbody>
            {signals === null ? (
              scanUnavailable ? (
                <tr>
                  <td colSpan={5}>
                    <EmptyState icon="[NODATA]" title={scanTitle} description={scanDescription} />
                  </td>
                </tr>
              ) : signalsFailed ? (
                <tr>
                  <td colSpan={5}>
                    <EmptyState
                      icon="[NODATA]"
                      title={t('資料不可用', 'Data Unavailable')}
                      description={t(
                        '無法取得訊號資料（後端未回應或回應格式不符）。這不是「今日無訊號」。',
                        'Failed to retrieve signals from backend. This does not mean zero signals.',
                      )}
                    />
                  </td>
                </tr>
              ) : (
                Array.from({ length: 5 }).map((_, i) => (
                  <tr key={i} className="skel-row" aria-hidden="true">
                    <td colSpan={5} style={{ padding: '10px 0' }}>
                      <div className="skel-line skeleton" />
                    </td>
                  </tr>
                ))
              )
            ) : visibleSignals && visibleSignals.length > 0 ? (
              visibleSignals.map((sig) => (
                <SignalRow
                  key={sig.stock_id}
                  sig={sig}
                  expanded={expanded === sig.stock_id}
                  onToggle={() => setExpanded(expanded === sig.stock_id ? null : sig.stock_id)}
                  onOpenChart={(code) => navigate(`/charts?symbol=${encodeURIComponent(code)}`)}
                  isEn={isEn}
                  t={t}
                />
              ))
            ) : (
              <tr>
                <td colSpan={5}>
                  <EmptyState
                    icon="[NODATA]"
                    title={search ? t('找不到符合的股票', 'No Matching Symbols') : scanUnavailable ? scanTitle : t('本次掃描沒有候選標的', 'No candidates in this scan')}
                    description={
                      search
                        ? t(`查無符合「${search}」的代碼，請嘗試其他代碼或清除搜尋。`, `No symbols match "${search}".`)
                        : scanUnavailable
                          ? scanDescription
                          : meta?.has_screen
                            ? t('可查看本次採用的資料、條件與各項得分。', 'Review the observations, thresholds and factor scores for this run.')
                            : t('已完成掃描，沒有符合條件的標的。', 'The scan finished with no matching symbols.')
                    }
                    action={search ? (
                      <button className="btn-secondary" onClick={() => setSearch('')}>
                        {t('清除搜尋篩選', 'Clear Filter')}
                      </button>
                    ) : undefined}
                  />
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
