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

/**
 * Edge-to-Edge Cardless 2K Quantitative Chart Studio.
 * Single 46px toolbar + compact quick-pick strip + full-bleed 3-panel 2K canvas (no box-in-box).
 */
export default function ChartStudio() {
  const { data } = useData();
  const { demoMode } = useTrustState();
  const renderRequest = useRef(0);
  const { theme } = useTheme();
  const { lang, t } = useLocale();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSym = (searchParams.get('symbol') || '2330').trim().split(/\s+/)[0] || '2330';

  const [inputCode, setInputCode] = useState(initialSym);
  const [activeCode, setActiveCode] = useState(initialSym);
  const [days, setDays] = useState<number>(120);
  const [dark, setDark] = useState<boolean>(theme !== 'light');
  const [track, setTrack] = useState<'PNG' | 'HTML'>('PNG');

  const [loading, setLoading] = useState<boolean>(false);
  const [meta, setMeta] = useState<ChartMetaResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [pngUrl, setPngUrl] = useState<string | null>(null);
  const [htmlUrl, setHtmlUrl] = useState<string | null>(null);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);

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

  useEffect(() => {
    if (!lightboxOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setLightboxOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [lightboxOpen]);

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
              '後端 2K 圖表引擎連線逾時或未回應，請確認 API 服務狀態。',
              'Chart rendering timed out or failed. Check the FastAPI server.',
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
    setActiveCode(clean);
    const next = new URLSearchParams(searchParams);
    next.set('symbol', clean);
    setSearchParams(next, { replace: true });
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
        {t('2K 機構級量化生圖工作坊', '2K Quantitative Chart Studio')}
      </h1>

      {/* 1. Single-Row 46px Edge-to-Edge Studio Toolbar (One Primary CTA, Zero Box-in-Box) */}
      <div className="studio-toolbar" role="toolbar" aria-label={t('圖表引擎控制列', 'Chart Engine Controls')}>
        <form
          className="studio-group"
          onSubmit={(e) => {
            e.preventDefault();
            handleSelectSymbol(inputCode);
          }}
        >
          <input
            type="text"
            className="studio-input"
            placeholder={t('代碼 2330 / TWII', '2330 / TWII')}
            value={inputCode}
            onChange={(e) => setInputCode(e.target.value)}
            aria-label={t('輸入股票或指數代碼', 'Enter ticker symbol')}
          />
          <button type="submit" className="btn-primary" disabled={loading}>
            {loading ? t('渲染中...', 'Rendering...') : t('產出圖表', 'Render')}
          </button>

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

          <button
            type="button"
            className="btn-secondary"
            disabled={loading}
            onClick={() => setDark((v) => !v)}
          >
            {dark ? t('底稿：深色', 'Canvas: Dark') : t('底稿：淺色', 'Canvas: Light')}
          </button>

          <button
            type="button"
            className="btn-secondary"
            disabled={loading}
            onClick={() => renderChart(activeCode, days, dark, true)}
          >
            {t('重繪', 'Redraw')}
          </button>
        </form>

        <div className="studio-group">
          <div className="segmented-ctrl" role="group" aria-label={t('輸出軌道', 'Chart Track')}>
            <button
              type="button"
              className={`seg-btn${track === 'PNG' ? ' active' : ''}`}
              aria-pressed={track === 'PNG'}
              onClick={() => setTrack('PNG')}
            >
              {t('2K 實體圖', '2K PNG')}
            </button>
            <button
              type="button"
              className={`seg-btn${track === 'HTML' ? ' active' : ''}`}
              aria-pressed={track === 'HTML'}
              onClick={() => setTrack('HTML')}
              disabled={!htmlUrl && !loading}
            >
              {t('互動 HTML5', 'Interactive')}
            </button>
          </div>

          {pngUrl && (
            <button type="button" className="btn-secondary" onClick={handleDownloadPng}>
              {t('匯出 PNG', 'PNG')}
            </button>
          )}
          {htmlUrl && (
            <button type="button" className="btn-secondary" onClick={handleDownloadHtml}>
              {t('匯出 HTML', 'HTML')}
            </button>
          )}
          {(pngUrl || htmlUrl) && (
            <button type="button" className="btn-secondary" onClick={handleOpenNewTab}>
              {t('全螢幕', 'Fullscreen')}
            </button>
          )}
        </div>
      </div>

      {/* 2. Compact 32px Quick Pick Strip (Unified Brand Accent) */}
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

      {/* 3. Full-Bleed Edge-to-Edge 2K Canvas (All 3 Panels Visible Above Fold) */}
      <div className={`studio-canvas${!dark ? ' is-light-canvas' : ''}`}>
        {loading ? (
          <div style={{ padding: '72px 24px', textAlign: 'center', color: 'var(--text-mid)' }}>
            <div className="mono" style={{ fontSize: '0.88rem', fontWeight: 600, marginBottom: 8, color: 'var(--text-bright)' }}>
              {t(
                `[RENDERING] UnifiedAssetEngine 決策分析與 2K 三面板繪製 (${activeCode} · ${days}D)...`,
                `[RENDERING] UnifiedAssetEngine analysis & 2K 3-panel render (${activeCode} · ${days}D)...`,
              )}
            </div>
            <div style={{ fontSize: '0.78rem', color: 'var(--text-dim)' }}>
              {t(
                '主圖 K 線 + MA20/60/120 + SMC FVG + PE 估值河流 + Volume Profile POC + 五重共振計畫 + MACD/RSI',
                'Candlesticks + MA20/60/120 + SMC FVG + PE Valuation River + Volume Profile POC + Risk-Bounded Plan + MACD/RSI',
              )}
            </div>
          </div>
        ) : errorMsg ? (
          <div style={{ padding: '40px 24px' }}>
            <EmptyState
              icon="[ERROR]"
              title={t('2K 生圖服務通訊異常', '2K Chart Service Communication Error')}
              description={errorMsg}
            />
          </div>
        ) : meta && !meta.available ? (
          <div style={{ padding: '40px 24px' }}>
            <EmptyState
              icon="[FAIL-CLOSED]"
              title={
                meta.reason === 'SYMBOL_NOT_IDENTIFIED'
                  ? t(`查無證券代碼「${activeCode}」`, `Unrecognized Symbol "${activeCode}"`)
                  : t(`標的「${activeCode}」尚無可用歷史 K 線資料`, `No Historical OHLCV Data for "${activeCode}"`)
              }
              description={
                meta.reason === 'SYMBOL_NOT_IDENTIFIED'
                  ? t(
                      '該代碼不在台灣上市櫃證券主檔 (SecuritiesMaster) 或核准指數別名內，系統拒絕捏造圖表。',
                      'This symbol is absent from SecuritiesMaster and approved index aliases; chart generation refused (fail-closed).',
                    )
                  : t(
                      `原因代碼：${meta.reason || 'NO_MARKET_DATA_FOR_CHART'}。系統嚴格恪守 Zero-Fake 原則，未載入真實 OHLCV 行情前絕不生成模擬或佔位假圖。`,
                      `Reason: ${meta.reason || 'NO_MARKET_DATA_FOR_CHART'}. Zero-Fake policy active: no synthetic or placeholder chart will be rendered without real OHLCV bars.`,
                    )
              }
            />
          </div>
        ) : track === 'HTML' && htmlUrl ? (
          <iframe
            src={htmlUrl}
            sandbox="allow-scripts allow-downloads"
            title={`Nexus QuantOS Interactive Chart ${activeCode}`}
            className="studio-iframe"
          />
        ) : pngUrl ? (
          <img
            src={pngUrl}
            alt={`${activeCode} 2K Institutional Quant Chart`}
            onClick={() => setLightboxOpen(true)}
            title={t('點擊放大檢視 2K 原生解析度', 'Click to inspect native 2K resolution')}
            className="studio-img"
          />
        ) : null}
      </div>

      {/* 4. Crisp 28px Spec Footer */}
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

      {lightboxOpen && pngUrl && (
        <div
          onClick={() => setLightboxOpen(false)}
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 9999,
            background: 'rgba(7, 9, 11, 0.95)',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              width: '100%',
              maxWidth: 1680,
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              marginBottom: 10,
            }}
          >
            <span className="mono" style={{ color: '#f2f3f5', fontWeight: 600, fontSize: '0.8rem' }}>
              {activeCode} · {meta?.width ?? '--'}×{meta?.height ?? '--'} px · {days}D
            </span>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn-primary" onClick={handleDownloadPng}>
                {t('下載 2K PNG 原圖', 'Download 2K PNG')}
              </button>
              <button type="button" className="btn-secondary" onClick={() => setLightboxOpen(false)}>
                {t('關閉', 'Close')}
              </button>
            </div>
          </div>
          <img
            src={pngUrl}
            alt={`${activeCode} Fullscreen 2K Chart`}
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: '96vw', maxHeight: '88vh', objectFit: 'contain' }}
          />
        </div>
      )}
    </div>
  );
}
