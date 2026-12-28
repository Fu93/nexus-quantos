import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import type { ChartMetaResponse } from '../api/types';
import { useData, useTrustState } from '../store/DataProvider';
import { useTheme } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';
import DemoPath from '../components/DemoPath';
import EmptyState from '../components/EmptyState';

const PRESET_TICKERS = [
  { code: '2330', zh: '2330 台積電', en: '2330 TSMC' },
  { code: '2454', zh: '2454 聯發科', en: '2454 MediaTek' },
  { code: '2317', zh: '2317 鴻海', en: '2317 Hon Hai' },
  { code: '2382', zh: '2382 廣達', en: '2382 Quanta' },
  { code: '2603', zh: '2603 長榮', en: '2603 Evergreen' },
  { code: '0050', zh: '0050 台灣50', en: '0050 TW50' },
  { code: 'TWII', zh: 'TWII 加權', en: 'TWII TAIEX' },
];

const LOOKBACK_OPTIONS = [90, 120, 180, 260] as const;

export default function ChartStudio() {
  const { data } = useData();
  const { demoMode } = useTrustState();
  const renderRequest = useRef(0);
  const { theme } = useTheme();
  const { lang, t } = useLocale();
  const [searchParams, setSearchParams] = useSearchParams();
  // The palette can navigate from one chart to another without remounting this page.
  const activeCode = (searchParams.get('symbol') || '').trim().split(/\s+/)[0].toUpperCase() || '2330';
  const [inputCode, setInputCode] = useState(activeCode);
  useEffect(() => setInputCode(activeCode), [activeCode]);
  const entered = inputCode.trim().split(/\s+/)[0].toUpperCase();
  const [days, setDays] = useState<number>(120);
  const [dark, setDark] = useState<boolean>(theme !== 'light');
  const [track, setTrack] = useState<'PNG' | 'HTML'>(() =>
    window.matchMedia?.('(max-width: 780px)').matches ? 'HTML' : 'PNG',
  );

  const [loading, setLoading] = useState<boolean>(false);
  const [meta, setMeta] = useState<ChartMetaResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [pngUrl, setPngUrl] = useState<string | null>(null);
  const [htmlUrl, setHtmlUrl] = useState<string | null>(null);
  const preview = useRef<HTMLDialogElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const [fit, setFit] = useState(false);

  const blobRefs = useRef<{ png: string | null; html: string | null }>({ png: null, html: null });

  const revokeBlobs = useCallback(() => {
    if (blobRefs.current.png) {
      URL.revokeObjectURL(blobRefs.current.png);
      blobRefs.current.png = null;
    }
    if (blobRefs.current.html) {
      URL.revokeObjectURL(blobRefs.current.html);
      blobRefs.current.html = null;
    }
  }, []);

  useEffect(() => {
    return () => revokeBlobs();
  }, [revokeBlobs]);

  const quickPickChips = useMemo(() => {
    const presetEnMap = new Map(PRESET_TICKERS.map((p) => [p.code, t(p.zh, p.en)]));
    const map = new Map<string, string>();
    if (data.signals) {
      for (const s of data.signals.slice(0, 5)) {
        const raw = (s.stock_id || '').trim();
        const c = raw.split(/\s+/)[0];
        if (c && !map.has(c)) {
          map.set(c, lang === 'en' ? presetEnMap.get(c) || c : raw);
        }
      }
    }
    for (const p of PRESET_TICKERS) {
      if (!map.has(p.code)) {
        map.set(p.code, t(p.zh, p.en));
      }
    }
    return Array.from(map.entries()).map(([code, label]) => ({ code, label }));
  }, [data.signals, lang, t]);

  const renderChart = useCallback(
    async (targetCode: string, targetDays: number, targetDark: boolean, forceRefresh: boolean) => {
      const clean = targetCode.trim().split(/\s+/)[0].toUpperCase();
      if (!clean) return;

      const request = ++renderRequest.current;
      preview.current?.close();
      setLoading(true);
      setErrorMsg(null);
      setMeta(null);
      setPngUrl(null);
      setHtmlUrl(null);
      revokeBlobs();

      try {
        const m = await api.chartMeta(clean, targetDays, targetDark, forceRefresh, lang);
        if (request !== renderRequest.current) return;
        if (!m) {
          revokeBlobs();
          setPngUrl(null);
          setHtmlUrl(null);
          setMeta(null);
          setErrorMsg(
            t(
              '圖表服務逾時，請檢查工作站連線。',
              'Check the connection to your workspace.',
            ),
          );
          return;
        }

        setMeta(m);
        if (!m.available) {
          revokeBlobs();
          setPngUrl(null);
          setHtmlUrl(null);
          return;
        }

        revokeBlobs();
        const darkQ = targetDark ? 'true' : 'false';
        const langQ = encodeURIComponent(lang);
        const version = m.generation ? `generation=${encodeURIComponent(m.generation)}` : `_=${Date.now()}`;
        const [pngBlob, htmlBlob] = await Promise.all([
          api.fetchChartBlob(
            `/api/terminal/chart/${encodeURIComponent(clean)}?days=${targetDays}&dark=${darkQ}&lang=${langQ}&format=png&${version}`,
          ),
          m.html_available
            ? api.fetchChartBlob(
                `/api/terminal/chart/${encodeURIComponent(clean)}?days=${targetDays}&dark=${darkQ}&lang=${langQ}&format=html&${version}`,
              )
            : Promise.resolve(null),
        ]);

        if (request !== renderRequest.current) return;
        if (!pngBlob) {
          setErrorMsg(t('圖檔下載失敗，請重新繪製。', 'Chart download failed. Try rendering again.'));
          return;
        }
        if (!htmlBlob) setTrack('PNG');
        const nextPng = pngBlob ? URL.createObjectURL(pngBlob) : null;
        const nextHtml = htmlBlob ? URL.createObjectURL(htmlBlob) : null;
        blobRefs.current = { png: nextPng, html: nextHtml };
        setPngUrl(nextPng);
        setHtmlUrl(nextHtml);
      } finally {
        if (request === renderRequest.current) setLoading(false);
      }
    },
    [revokeBlobs, lang, t],
  );

  useEffect(() => {
    void renderChart(activeCode, days, dark, false);
    return () => { renderRequest.current++; };
  }, [activeCode, days, dark, renderChart]);

  const handleSelectSymbol = (sym: string) => {
    const clean = sym.trim().split(/\s+/)[0].toUpperCase();
    if (!clean) return;
    setInputCode(clean);
    if (clean === activeCode) {
      void renderChart(activeCode, days, dark, true);
      return;
    }
    const next = new URLSearchParams(searchParams);
    next.set('symbol', clean);
    setSearchParams(next, { replace: true });
  };

  const inspectImage = () => {
    setFit(false);
    preview.current?.showModal();
    // The latest candles are at the right of the first panel.
    requestAnimationFrame(() => {
      const area = viewport.current;
      if (!area) return;
      area.scrollLeft = area.scrollWidth - area.clientWidth;
      area.scrollTop = Math.max(0, area.scrollHeight * 0.3 - area.clientHeight / 2);
      area.focus({ preventScroll: true });
    });
  };

  const handleDownloadPng = () => {
    if (!pngUrl) return;
    const a = document.createElement('a');
    a.href = pngUrl;
    a.download = `${activeCode}_${days}d_nexus_quantos_2k.png`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  };

  const handleDownloadHtml = () => {
    if (!htmlUrl) return;
    const a = document.createElement('a');
    a.href = htmlUrl;
    a.download = `${activeCode}_nexus_quantos_interactive.html`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  };

  const handleOpenNewTab = () => {
    const url = track === 'HTML' ? htmlUrl : pngUrl;
    if (url) {
      window.open(url, '_blank', 'noopener,noreferrer');
    }
  };

  return (
    <div className="view-flush">
      <DemoPath step="charts" symbol={activeCode} />
      <h1 className="visually-hidden">
        {t('技術分析圖表 · 2K PNG 與互動 HTML', 'Technical analysis · 2K PNG and interactive HTML')}
      </h1>

      <div className="studio-toolbar" role="group" aria-label={t('圖表控制列', 'Chart controls')}>
        <form
          className="studio-group studio-query"
          onSubmit={(e) => {
            e.preventDefault();
            if (!loading) handleSelectSymbol(inputCode);
          }}
        >
          <input
            type="text"
            className="studio-input"
            placeholder={t('代碼 2330 / TWII', '2330 / TWII')}
            value={inputCode}
            onChange={(e) => setInputCode(e.target.value)}
            aria-label={t('輸入股票或指數代碼', 'Enter ticker symbol')}
            autoComplete="off"
            spellCheck={false}
          />
          <button type="submit" className="btn-primary" disabled={loading || !entered}>
            {loading ? t('繪製中…', 'Rendering…') : entered === activeCode
              ? t('重繪', 'Redraw') : t('查詢', 'Render')}
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={loading}
            onClick={() => setDark((v) => !v)}
          >
            {dark ? t('PNG 深色', 'Dark PNG') : t('PNG 淺色', 'Light PNG')}
          </button>
        </form>
        <div className="studio-group studio-modes">
          <div className="segmented-ctrl" role="group" aria-label={t('回看區間', 'Lookback Window')}>
            {LOOKBACK_OPTIONS.map((d) => (
              <button
                key={d}
                type="button"
                className={`seg-btn mono${days === d ? ' active' : ''}`}
                aria-pressed={days === d}
                disabled={loading}
                onClick={() => setDays(d)}
              >
                {d}D
              </button>
            ))}
          </div>
          <div className="segmented-ctrl" role="group" aria-label={t('圖表模式', 'Chart Track')}>
            <button
              type="button"
              className={`seg-btn${track === 'PNG' ? ' active' : ''}`}
              aria-pressed={track === 'PNG'}
              onClick={() => setTrack('PNG')}
            >
              2K PNG
            </button>
            <button
              type="button"
              className={`seg-btn${track === 'HTML' ? ' active' : ''}`}
              aria-pressed={track === 'HTML'}
              onClick={() => setTrack('HTML')}
              disabled={!htmlUrl && !loading}
            >
              {t('互動圖', 'Interactive')}
            </button>
          </div>
        </div>
        <div className="studio-group studio-exports">
          {pngUrl && (
            <button type="button" className="btn-secondary" onClick={handleDownloadPng}>
              {t('下載 PNG', 'Save PNG')}
            </button>
          )}
          {htmlUrl && (
            <button type="button" className="btn-secondary" onClick={handleDownloadHtml}>
              {t('下載 HTML', 'Save HTML')}
            </button>
          )}
          {(pngUrl || htmlUrl) && (
            <button type="button" className="btn-secondary" onClick={handleOpenNewTab}>
              {t('新分頁', 'Open tab')} <span aria-hidden="true">↗</span>
            </button>
          )}
        </div>
      </div>

      <div className="studio-quickbar" role="group" aria-label={t('快速切換標的', 'Quick Pick Symbols')}>
        <span className="studio-quick-label">{t('快速選股', 'PRESETS')}</span>
        {quickPickChips.map((item) => (
          <button
            key={item.code}
            type="button"
            className={`studio-chip${activeCode === item.code ? ' is-active' : ''}`}
            onClick={() => handleSelectSymbol(item.code)}
            disabled={loading || (demoMode.isDemo && item.code === 'TWII')}
            title={demoMode.isDemo && item.code === 'TWII'
              ? t('快照僅含指數收盤價，請至總覽查看基準。', 'The snapshot contains index closes only. See Overview for TAIEX.')
              : undefined}
          >
            {item.label}{demoMode.isDemo && item.code === 'TWII' && t(' · 僅收盤', ' · Closes only')}
          </button>
        ))}
      </div>

      <div className={`studio-canvas${!dark && track === 'PNG' ? ' is-light-canvas' : ''}`}
        aria-busy={loading} aria-live="polite">
        {loading ? (
          <div style={{ padding: '72px 24px', textAlign: 'center', color: 'var(--text-mid)' }}>
            <div className="mono" style={{ fontSize: '0.88rem', fontWeight: 600, marginBottom: 8, color: 'var(--text-bright)' }}>
              {t(
                `正在繪製 ${activeCode} 最近 ${days} 個交易日的走勢…`,
                `Preparing ${activeCode} · last ${days} sessions…`,
              )}
            </div>
            <div style={{ fontSize: '0.78rem', color: 'var(--text-dim)' }}>
              {t(
                'PNG 顯示價格、成交量與動能。互動版可切換日週線、重設 AVWAP 起算日。',
                'The PNG shows price, volume and momentum. Switch time frames or re-anchor AVWAP in the interactive chart.',
              )}
            </div>
          </div>
        ) : errorMsg ? (
          <div style={{ padding: '40px 24px' }}>
            <EmptyState
              icon="◇"
              title={t('圖表載入失敗，請重新整理', 'Could not load the chart. Refresh to retry.')}
              description={errorMsg}
            />
          </div>
        ) : meta && !meta.available ? (
          <div style={{ padding: '40px 24px' }}>
            <EmptyState
              icon="◇"
              title={
                meta.reason === 'SYMBOL_NOT_IDENTIFIED'
                  ? t(`查無證券代碼「${activeCode}」`, `Unrecognized Symbol "${activeCode}"`)
                  : t(`標的「${activeCode}」尚無可用歷史 K 線資料`, `No Historical OHLCV Data for "${activeCode}"`)
              }
              description={
                meta.reason === 'SYMBOL_NOT_IDENTIFIED'
                  ? t(
                      '請輸入上市、上櫃證券代號或支援的指數名稱。',
                      'Enter a TWSE or TPEx symbol or a supported index name.',
                    )
                  : t(
                      '請先同步研究工作區的個股歷史，再重新整理圖表。全台股行情可另查交易所日線。',
                      'Sync price history in the research workspace and refresh the chart. Exchange reports are available in Taiwan market.',
                    )
              }
            />
            {meta.reason !== 'SYMBOL_NOT_IDENTIFIED' && /^[0-9]{4}$/.test(activeCode) && (
              <p><code>quantos sync --type history --codes {activeCode}</code></p>
            )}
            <a href={`/market?lang=${lang}&symbol=${encodeURIComponent(activeCode)}`}>
              {t('查詢全台股行情', 'Open Taiwan market')}
            </a>
            {meta.reason && <details><summary>{t('技術詳情', 'Technical details')}</summary>{meta.reason}</details>}
          </div>
        ) : track === 'HTML' && htmlUrl ? (
          <iframe
            src={htmlUrl}
            sandbox="allow-scripts allow-downloads"
            title={`Nexus QuantOS Interactive Chart ${activeCode}`}
            className="studio-iframe"
          />
        ) : pngUrl ? (
          <button type="button" className="studio-zoom"
            aria-label={t('檢視原始大小', 'Inspect at actual size')}
            aria-haspopup="dialog" onClick={inspectImage}>
            <img src={pngUrl} alt={t(`${activeCode} 日線圖`, `${activeCode} daily chart`)}
              title={t('點擊放大檢視 2K 原生解析度', 'Click to inspect native 2K resolution')}
              className="studio-img" />
          </button>
        ) : null}
      </div>

      <div className="studio-specbar">
        <span>
          {meta?.available
            ? `${meta.code} · ${meta.width ?? '--'}×${meta.height ?? '--'} px · ${
                meta.png_size_bytes ? `${Math.round(meta.png_size_bytes / 1024)} KB` : '--'
              } · ${meta.bars ?? days}D · ${t('末筆', 'As of')} ${meta.data_date ?? '—'}`
            : `InstitutionalChartEngine · ${activeCode} · ${days}D`}
        </span>
        <span>
          {meta?.comparison
            ? `${meta.comparison.start} – ${meta.comparison.end} · ${activeCode} ${meta.comparison.stock_pct.toFixed(2)}% · TAIEX ${meta.comparison.taiex_pct.toFixed(2)}% · ${meta.comparison.excess_pp.toFixed(2)} pp`
            : t('點擊放大圖片，互動模式可選擇 AVWAP 起點。', 'Click to enlarge. Switch to Interactive to re-anchor AVWAP.')}
        </span>
      </div>

      {pngUrl && (
        <dialog ref={preview} className="studio-preview" aria-labelledby="preview-title"
          onClick={(event) => { if (event.target === event.currentTarget) preview.current?.close(); }}>
          <header>
            <strong className="mono" id="preview-title">
              {activeCode} · {meta?.width}×{meta?.height} px · {meta?.bars ?? days}D
            </strong>
            <div className="studio-group">
              <button type="button" className="btn-secondary" onClick={() => setFit(!fit)}>
                {fit ? t('原始大小', 'Actual size') : t('符合視窗', 'Fit window')}
              </button>
              <button type="button" className="btn-secondary" onClick={handleDownloadPng}>
                {t('下載 PNG', 'Save PNG')}
              </button>
              <button type="button" className="btn-primary" onClick={() => preview.current?.close()}>
                {t('關閉', 'Close')}
              </button>
            </div>
          </header>
          <div ref={viewport} className={`studio-viewport${fit ? ' is-fit' : ''}`} role="region"
            aria-label={t('可捲動的原始圖表', 'Scrollable chart')} tabIndex={0}>
            <img src={pngUrl} alt={t(`${activeCode} 原始圖表`, `${activeCode} full resolution`)}
              width={meta?.width ?? undefined} height={meta?.height ?? undefined} />
          </div>
        </dialog>
      )}
    </div>
  );
}
