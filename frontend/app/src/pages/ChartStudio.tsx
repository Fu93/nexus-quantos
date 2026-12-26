import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import type { ChartMetaResponse } from '../api/types';
import { useData } from '../store/DataProvider';
import { useTheme } from '../theme/useTheme';
import { useLocale } from '../i18n/useLocale';
import { Card, SectionHead } from '../components/primitives';
import EmptyState from '../components/EmptyState';

const PRESET_TICKERS = [
  { code: '2330', zh: '2330 台積電', en: '2330 TSMC' },
  { code: '2454', zh: '2454 聯發科', en: '2454 MediaTek' },
  { code: '2317', zh: '2317 鴻海', en: '2317 Hon Hai' },
  { code: '2382', zh: '2382 廣達', en: '2382 Quanta' },
  { code: '2603', zh: '2603 長榮', en: '2603 Evergreen' },
  { code: '0050', zh: '0050 元大台灣50', en: '0050 Taiwan 50 ETF' },
  { code: 'TWII', zh: 'TWII 加權指數', en: 'TWII TAIEX' },
];

const LOOKBACK_OPTIONS = [90, 120, 180, 260] as const;

export default function ChartStudio() {
  const { data } = useData();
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

  // 動態合併今日選股訊號中的標的作為快捷按鈕
  const quickPickChips = useMemo(() => {
    const map = new Map<string, string>();
    if (data.signals) {
      for (const s of data.signals.slice(0, 6)) {
        const raw = (s.stock_id || '').trim();
        const c = raw.split(/\s+/)[0];
        if (c && !map.has(c)) {
          map.set(c, raw);
        }
      }
    }
    for (const p of PRESET_TICKERS) {
      if (!map.has(p.code)) {
        map.set(p.code, t(p.zh, p.en));
      }
    }
    return Array.from(map.entries()).map(([code, label]) => ({ code, label }));
  }, [data.signals, t]);

  const renderChart = useCallback(
    async (targetCode: string, targetDays: number, targetDark: boolean, forceRefresh: boolean) => {
      const clean = targetCode.trim().split(/\s+/)[0].toUpperCase();
      if (!clean) return;

      setLoading(true);
      setErrorMsg(null);

      try {
        const m = await api.chartMeta(clean, targetDays, targetDark, forceRefresh, lang);
        if (!m) {
          revokeBlobs();
          setPngUrl(null);
          setHtmlUrl(null);
          setMeta(null);
          setErrorMsg(
            t(
              '後端 2K 圖表引擎連線逾時或未回應，請確認 API 服務狀態。',
              '2K Chart Engine request timed out or failed; verify the FastAPI backend is running.',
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
        const cacheBust = Date.now();
        const [pngBlob, htmlBlob] = await Promise.all([
          api.fetchChartBlob(`/api/terminal/chart/${encodeURIComponent(clean)}?days=${targetDays}&dark=${darkQ}&lang=${langQ}&format=png&_=${cacheBust}`),
          m.html_available
            ? api.fetchChartBlob(`/api/terminal/chart/${encodeURIComponent(clean)}?days=${targetDays}&dark=${darkQ}&lang=${langQ}&format=html&_=${cacheBust}`)
            : Promise.resolve(null),
        ]);

        const nextPng = pngBlob ? URL.createObjectURL(pngBlob) : null;
        const nextHtml = htmlBlob ? URL.createObjectURL(htmlBlob) : null;
        blobRefs.current = { png: nextPng, html: nextHtml };
        setPngUrl(nextPng);
        setHtmlUrl(nextHtml);
      } finally {
        setLoading(false);
      }
    },
    [revokeBlobs, lang, t],
  );

  useEffect(() => {
    renderChart(activeCode, days, dark, false);
  }, [activeCode, days, dark, renderChart]);

  const handleSelectSymbol = (sym: string) => {
    const clean = sym.trim().split(/\s+/)[0].toUpperCase();
    if (!clean) return;
    setInputCode(clean);
    setActiveCode(clean);
    setSearchParams({ symbol: clean }, { replace: true });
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
    <div className="view">
      <SectionHead
        title={t('2K 機構級量化生圖工作坊 (InstitutionalChartEngine)', '2K Quantitative Chart Studio (InstitutionalChartEngine)')}
        sub={t(
          '雙軌輸出：高解析三面板出版級量化實體圖 (PNG) + 100% 離線 TradingView v5.2 全息互動儀表板 (HTML5)',
          'Dual-track output: High-DPI 3-panel publication PNG + 100% offline TradingView v5.2 interactive HTML5 dashboard',
        )}
        right={
          meta?.available ? (
            <span className="section-sub mono">
              {meta.code} · {meta.width ?? '--'}x{meta.height ?? '--'} px ·{' '}
              {meta.png_size_bytes ? `${Math.round(meta.png_size_bytes / 1024)} KB` : '--'} · {meta.generated_at ?? '--'}
            </span>
          ) : undefined
        }
      />

      <Card style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center', justifyContent: 'space-between' }}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              handleSelectSymbol(inputCode);
            }}
            style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}
          >
            <input
              type="text"
              className="signals-search"
              style={{ width: 170 }}
              placeholder={t('輸入代碼 (如 2330, TWII)', 'Symbol (e.g. 2330, TWII)')}
              value={inputCode}
              onChange={(e) => setInputCode(e.target.value)}
              aria-label={t('輸入股票或指數代碼', 'Enter ticker symbol')}
            />
            <button type="submit" className="btn-primary" disabled={loading} style={{ padding: '7px 14px', fontSize: 13 }}>
              {loading ? t('渲染中...', 'Rendering...') : t('產出量化圖', 'Render Chart')}
            </button>

            <div style={{ display: 'inline-flex', gap: 4, marginLeft: 4 }}>
              {LOOKBACK_OPTIONS.map((d) => (
                <button
                  key={d}
                  type="button"
                  className={days === d ? 'btn-primary' : 'btn-secondary'}
                  style={{ padding: '6px 10px', fontSize: 12 }}
                  disabled={loading}
                  onClick={() => setDays(d)}
                >
                  {t(`${d}日K`, `${d}D`)}
                </button>
              ))}
            </div>

            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '6px 10px', fontSize: 12 }}
              disabled={loading}
              onClick={() => setDark((v) => !v)}
            >
              {dark ? t('底稿：深色戰情', 'Canvas: Dark') : t('底稿：淺色出版', 'Canvas: Light')}
            </button>

            <button
              type="button"
              className="btn-secondary"
              style={{ padding: '6px 10px', fontSize: 12 }}
              disabled={loading}
              onClick={() => renderChart(activeCode, days, dark, true)}
            >
              {t('強制重繪', 'Force Redraw')}
            </button>
          </form>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <button
              type="button"
              className={track === 'PNG' ? 'btn-primary' : 'btn-secondary'}
              style={{ padding: '6px 12px', fontSize: 12 }}
              onClick={() => setTrack('PNG')}
            >
              {t('軌道一：2K 實體圖 (PNG)', 'Track 1: 2K PNG')}
            </button>
            <button
              type="button"
              className={track === 'HTML' ? 'btn-primary' : 'btn-secondary'}
              style={{ padding: '6px 12px', fontSize: 12 }}
              onClick={() => setTrack('HTML')}
              disabled={!htmlUrl && !loading}
            >
              {t('軌道二：全息互動圖 (HTML5)', 'Track 2: Interactive HTML5')}
            </button>
            {pngUrl && (
              <button
                type="button"
                className="btn-accent"
                style={{ padding: '6px 12px', fontSize: 12 }}
                onClick={handleDownloadPng}
              >
                {t('下載 2K PNG', 'Download PNG')}
              </button>
            )}
            {htmlUrl && (
              <button
                type="button"
                className="btn-secondary"
                style={{ padding: '6px 12px', fontSize: 12 }}
                onClick={handleDownloadHtml}
              >
                {t('下載互動 HTML', 'Download HTML')}
              </button>
            )}
            {(pngUrl || htmlUrl) && (
              <button
                type="button"
                className="btn-secondary"
                style={{ padding: '6px 12px', fontSize: 12 }}
                onClick={handleOpenNewTab}
              >
                {t('新分頁全螢幕', 'Open Fullscreen')}
              </button>
            )}
          </div>
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 12, alignItems: 'center' }}>
          <span style={{ fontSize: 12, color: 'var(--text-dim)' }}>{t('快速選股：', 'Quick Pick:')}</span>
          {quickPickChips.map((item) => (
            <button
              key={item.code}
              type="button"
              onClick={() => handleSelectSymbol(item.code)}
              disabled={loading}
              style={{
                padding: '3px 9px',
                fontSize: 12,
                borderRadius: 4,
                cursor: loading ? 'not-allowed' : 'pointer',
                border: activeCode === item.code ? '1px solid var(--amber-terminal, #f59e0b)' : '1px solid var(--line)',
                background: activeCode === item.code ? 'rgba(245, 158, 11, 0.14)' : 'var(--bg-raised)',
                color: activeCode === item.code ? 'var(--amber-terminal, #f59e0b)' : 'var(--text)',
                fontFamily: 'var(--mono)',
              }}
            >
              {item.label}
            </button>
          ))}
        </div>
      </Card>

      <Card style={{ padding: 0, overflow: 'hidden', minHeight: 540 }}>
        {loading ? (
          <div style={{ padding: '80px 24px', textAlign: 'center', color: 'var(--text-mid)' }}>
            <div className="mono" style={{ fontSize: 14, fontWeight: 600, marginBottom: 8, color: 'var(--text-bright)' }}>
              {t(
                `[RENDERING] 正在執行 UnifiedAssetEngine 決策卡分析與 2K 三面板繪製 (${activeCode} · ${days}日K)...`,
                `[RENDERING] Running UnifiedAssetEngine decision analysis & 2K 3-panel render (${activeCode} · ${days}D)...`,
              )}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--text-dim)' }}>
              {t(
                '涵蓋：主圖 K 線 + MA20/60/120 + SMC 缺口 + PE 估值河流 + Volume Profile POC + 五重共振進出場計畫 + MACD/RSI',
                'Layers: Candlesticks + MA20/60/120 + SMC FVG + PE Valuation River + Volume Profile POC + Risk-Bounded Trade Plan + MACD/RSI',
              )}
            </div>
          </div>
        ) : errorMsg ? (
          <div style={{ padding: '48px 24px' }}>
            <EmptyState icon="[ERROR]" title={t('2K 生圖服務通訊異常', '2K Chart Service Communication Error')} description={errorMsg} />
          </div>
        ) : meta && !meta.available ? (
          <div style={{ padding: '48px 24px' }}>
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
            style={{ width: '100%', height: '74vh', minHeight: 560, border: 'none', display: 'block', background: '#131722' }}
          />
        ) : pngUrl ? (
          <div style={{ background: dark ? '#080d17' : '#f8fafc', padding: 12, textAlign: 'center' }}>
            <img
              src={pngUrl}
              alt={`${activeCode} 2K Institutional Quant Chart`}
              onClick={() => setLightboxOpen(true)}
              title={t('點擊放大檢視 2K 原生解析度', 'Click to inspect native 2K resolution')}
              style={{
                maxWidth: '100%',
                height: 'auto',
                borderRadius: 6,
                border: '1px solid var(--line)',
                cursor: 'zoom-in',
                boxShadow: '0 10px 30px rgba(0, 0, 0, 0.35)',
              }}
            />
            <div className="mono" style={{ marginTop: 8, fontSize: 11.5, color: 'var(--text-dim)' }}>
              {t(
                '點擊圖片可開啟全螢幕 2K 原生解析度檢視 · 切換至「軌道二：全息互動圖」可操作十字游標、重錨定 AVWAP 與導出 4K 圖檔',
                'Click image for fullscreen 2K zoom (Esc to close) · Switch to Track 2 for interactive crosshair & AVWAP re-anchoring',
              )}
            </div>
          </div>
        ) : null}
      </Card>

      {lightboxOpen && pngUrl && (
        <div
          onClick={() => setLightboxOpen(false)}
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 9999,
            background: 'rgba(4, 8, 16, 0.94)',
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
            <span className="mono" style={{ color: 'var(--text-bright)', fontWeight: 700, fontSize: 13 }}>
              {activeCode} · {meta?.width ?? '--'}x{meta?.height ?? '--'} px · {days}D
            </span>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn-primary" style={{ padding: '5px 12px', fontSize: 12 }} onClick={handleDownloadPng}>
                {t('下載 2K PNG 原圖', 'Download 2K PNG')}
              </button>
              <button
                type="button"
                className="btn-secondary"
                style={{ padding: '5px 12px', fontSize: 12 }}
                onClick={() => setLightboxOpen(false)}
              >
                {t('關閉', 'Close')}
              </button>
            </div>
          </div>
          <img
            src={pngUrl}
            alt={`${activeCode} Fullscreen 2K Chart`}
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: '96vw', maxHeight: '88vh', objectFit: 'contain', borderRadius: 4 }}
          />
        </div>
      )}
    </div>
  );
}
