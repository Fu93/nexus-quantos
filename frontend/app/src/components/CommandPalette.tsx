import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useLocale } from '../i18n/useLocale';
import { useTheme } from '../theme/useTheme';
import { useData } from '../store/DataProvider';
import { IconSearch } from './Icons';

export const OPEN_COMMAND_PALETTE_EVENT = 'quantos:open-command-palette';

interface PaletteAction {
  id: string;
  group: 'nav' | 'ticker' | 'action';
  label: string;
  hint: string;
  keywords: string;
  run: () => void;
}

const POPULAR_TICKERS = [
  { code: '2330', zh: '台積電', en: 'TSMC' },
  { code: '2454', zh: '聯發科', en: 'MediaTek' },
  { code: '2317', zh: '鴻海', en: 'Hon Hai' },
  { code: '2382', zh: '廣達', en: 'Quanta' },
  { code: '2603', zh: '長榮', en: 'Evergreen' },
  { code: '0050', zh: '元大台灣50', en: 'Taiwan 50 ETF' },
  { code: 'TWII', zh: '加權指數', en: 'TAIEX Index' },
];

/**
 * Apple Spotlight / Stripe Command Palette (Cmd/Ctrl + K)
 * Built on the native <dialog> top-layer primitive with showModal(),
 * Esc dismissal, click-outside light-dismiss fallback, and keyboard navigation.
 */
export default function CommandPalette() {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const navigate = useNavigate();
  const { t, toggleLang, isEn } = useLocale();
  const { theme, toggle: toggleTheme } = useTheme();
  const { refresh } = useData();

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [selectedIdx, setSelectedIdx] = useState(0);

  const openPalette = () => {
    setQuery('');
    setSelectedIdx(0);
    setOpen(true);
    const dlg = dialogRef.current;
    if (dlg && !dlg.open) {
      if (typeof dlg.showModal === 'function') {
        dlg.showModal();
      } else {
        dlg.setAttribute('open', '');
      }
    }
    requestAnimationFrame(() => inputRef.current?.focus());
  };

  const closePalette = () => {
    const dlg = dialogRef.current;
    if (dlg && dlg.open) {
      if (typeof dlg.close === 'function') {
        dlg.close();
      } else {
        dlg.removeAttribute('open');
      }
    }
    setOpen(false);
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (dialogRef.current?.open) {
          closePalette();
        } else {
          openPalette();
        }
      }
    };
    const onCustomOpen = () => openPalette();
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener(OPEN_COMMAND_PALETTE_EVENT, onCustomOpen);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener(OPEN_COMMAND_PALETTE_EVENT, onCustomOpen);
    };
  }, []);

  // Light-dismiss fallback for browsers without native dialog closedby="any"
  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const onDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e) && dlg.open) {
        closePalette();
      }
      pressedOutside = false;
    };
    const onClose = () => setOpen(false);
    dlg.addEventListener('pointerdown', onDown);
    dlg.addEventListener('pointerup', onUp);
    dlg.addEventListener('close', onClose);
    return () => {
      dlg.removeEventListener('pointerdown', onDown);
      dlg.removeEventListener('pointerup', onUp);
      dlg.removeEventListener('close', onClose);
    };
  }, []);

  const allItems = useMemo<PaletteAction[]>(() => {
    const navItems: PaletteAction[] = [
      { id: 'nav-overview', group: 'nav', label: t('收盤檢視', 'Overview'), hint: '/', keywords: 'overview home taiex dashboard 總覽', run: () => navigate('/') },
      { id: 'nav-signals', group: 'nav', label: t('訊號中心', 'Signals'), hint: '/signals', keywords: 'signals macd breakout radar 訊號', run: () => navigate('/signals') },
      { id: 'nav-charts', group: 'nav', label: t('2K 圖表', '2K Chart Studio'), hint: '/charts', keywords: 'chart 2k png html tradingview technical analysis 技術分析 均線 生圖', run: () => navigate('/charts') },
      { id: 'nav-exec', group: 'nav', label: t('執行與配置 (BL / HRP / OMS)', 'Execution & Allocation'), hint: '/execution', keywords: 'execution hrp black-litterman oms friction audit 執行 配置', run: () => navigate('/execution') },
      { id: 'nav-research', group: 'nav', label: t('績效與研究 (WFO / 因子)', 'Research & Performance'), hint: '/research', keywords: 'research performance walkforward factors 績效 因子', run: () => navigate('/research') },
      { id: 'nav-ops', group: 'nav', label: t('系統維運與健康監控', 'System Ops & Health'), hint: '/ops', keywords: 'ops health ml provenance schedules 系統 維運', run: () => navigate('/ops') },
    ];
    const tickerItems: PaletteAction[] = POPULAR_TICKERS.map((tk) => ({
      id: `tk-${tk.code}`,
      group: 'ticker',
      label: `${tk.code} ${t(tk.zh, tk.en)}`,
      hint: t('開啟技術分析圖', 'Open technical chart'),
      keywords: `${tk.code} ${tk.zh} ${tk.en} chart`,
      run: () => navigate(`/charts?symbol=${encodeURIComponent(tk.code)}`),
    }));
    const actionItems: PaletteAction[] = [
      {
        id: 'act-theme',
        group: 'action',
        label: theme === 'dark' ? t('切換為淺色外觀 (Light)', 'Switch to Light Appearance') : t('切換為深色外觀 (Dark)', 'Switch to Dark Appearance'),
        hint: 'Theme',
        keywords: 'theme light dark appearance 主題 淺色 深色',
        run: () => toggleTheme(),
      },
      {
        id: 'act-lang',
        group: 'action',
        label: isEn ? '切換為繁體中文 (Traditional Chinese)' : 'Switch to English Interface (EN)',
        hint: 'Locale',
        keywords: 'language locale english chinese 語系 英文 中文',
        run: () => toggleLang(),
      },
      {
        id: 'act-refresh',
        group: 'action',
        label: t('重新整理即時遙測數據', 'Refresh Live Telemetry'),
        hint: 'Sync',
        keywords: 'refresh reload sync data 刷新',
        run: () => { void refresh(); },
      },
      {
        id: 'act-decision',
        group: 'action',
        label: t('開啟收盤研究報告', 'Open closing report'),
        hint: '/decision',
        keywords: 'decision report review dashboard snapshot 收盤 決策 圖表 研究 報告',
        run: () => { window.open(`/decision?lang=${isEn ? 'en' : 'zh-TW'}`, '_blank', 'noopener,noreferrer'); },
      },
      {
        id: 'act-terminal',
        group: 'action',
        label: t('開啟台股四分割終端', 'Open Nexus Trading Terminal'),
        hint: '/terminal',
        keywords: 'nexus trading terminal 4-tile workspace bloomberg 四分割 彭博 終端',
        run: () => { window.open(`/terminal?lang=${isEn ? 'en' : 'zh-TW'}`, '_blank', 'noopener,noreferrer'); },
      },
    ];
    return [...navItems, ...tickerItems, ...actionItems];
  }, [navigate, t, theme, toggleTheme, isEn, toggleLang, refresh]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return allItems;
    const matched = allItems.filter(
      (item) =>
        item.label.toLowerCase().includes(q) ||
        item.keywords.toLowerCase().includes(q) ||
        item.hint.toLowerCase().includes(q),
    );
    // Allow instant arbitrary TWSE/global ticker lookup (e.g. "2308" or "NVDA")
    const cleanTicker = query.trim().toUpperCase();
    if (/^[A-Z0-9]{4,6}$/.test(cleanTicker) && !matched.some((m) => m.id === `tk-${cleanTicker}`)) {
      matched.unshift({
        id: `tk-custom-${cleanTicker}`,
        group: 'ticker',
        label: t(`查看 ${cleanTicker} 的 2K 技術分析圖`, `Render ${cleanTicker} in 2K Chart Studio`),
        hint: `/charts?symbol=${cleanTicker}`,
        keywords: cleanTicker,
        run: () => navigate(`/charts?symbol=${encodeURIComponent(cleanTicker)}`),
      });
    }
    return matched;
  }, [allItems, query, navigate, t]);

  useEffect(() => {
    setSelectedIdx(0);
  }, [query]);

  const executeItem = (item: PaletteAction) => {
    closePalette();
    item.run();
  };

  const onInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      closePalette();
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setSelectedIdx((i) => (filtered.length > 0 ? (i + 1) % filtered.length : 0));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setSelectedIdx((i) => (filtered.length > 0 ? (i - 1 + filtered.length) % filtered.length : 0));
    } else if (e.key === 'Enter' && filtered[selectedIdx]) {
      e.preventDefault();
      executeItem(filtered[selectedIdx]);
    }
  };

  const groups: Array<{ key: 'nav' | 'ticker' | 'action'; title: string }> = [
    { key: 'nav', title: t('工作區導覽', 'Navigation') },
    { key: 'ticker', title: t('快速開啟 2K 圖表', 'Quick Chart Lookup') },
    { key: 'action', title: t('系統操作', 'Actions') },
  ];

  let flatCursor = -1;

  return (
    <dialog
      ref={dialogRef}
      className="quantos-dialog"
      aria-label={t('快速指令與搜尋面板', 'Quick Command Palette')}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="cmd-header">
        <IconSearch size={16} style={{ color: 'var(--text-dim)', flexShrink: 0 }} />
        <input
          ref={inputRef}
          type="text"
          className="cmd-input"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={onInputKeyDown}
          placeholder={t('輸入標的代號（如 2330）、頁面或指令...', 'Search tickers (e.g. 2330), workspaces, or actions...')}
          aria-label={t('搜尋指令或股票代號', 'Search commands or ticker symbols')}
        />
        <span className="kbd-hint">ESC</span>
      </div>

      <div className="cmd-list" role="listbox" aria-label={t('搜尋結果', 'Command Results')}>
        {open && filtered.length === 0 ? (
          <div style={{ padding: '24px 12px', textAlign: 'center', color: 'var(--text-dim)', fontSize: 13 }}>
            {t('找不到符合的指令或代號', 'No matching commands or symbols')}
          </div>
        ) : (
          groups.map((g) => {
            const items = filtered.filter((it) => it.group === g.key);
            if (items.length === 0) return null;
            return (
              <div key={g.key}>
                <div className="cmd-group-label">{g.title}</div>
                {items.map((item) => {
                  flatCursor += 1;
                  const idx = flatCursor;
                  const isSel = idx === selectedIdx;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      role="option"
                      aria-selected={isSel}
                      className={`cmd-item${isSel ? ' is-selected' : ''}`}
                      onMouseEnter={() => setSelectedIdx(idx)}
                      onClick={() => executeItem(item)}
                    >
                      <span>{item.label}</span>
                      <span className="cmd-item-sub">{item.hint}</span>
                    </button>
                  );
                })}
              </div>
            );
          })
        )}
      </div>

      <div className="cmd-footer">
        <span>{t('↑↓ 移動 · Enter 執行 · Esc 關閉', '↑↓ Navigate · Enter Select · Esc Close')}</span>
        <span className="mono">Nexus QuantOS v2.2.0</span>
      </div>
    </dialog>
  );
}
