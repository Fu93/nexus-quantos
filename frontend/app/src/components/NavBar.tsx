import { useState } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { useLocale } from '../i18n/useLocale';
import { useTheme } from '../theme/useTheme';
import { OPEN_COMMAND_PALETTE_EVENT } from './CommandPalette';
import {
  IconActivity,
  IconArrowUpRight,
  IconCandles,
  IconHome,
  IconMoon,
  IconRadar,
  IconSearch,
  IconServer,
  IconSliders,
  IconSun,
  IconTerminal,
} from './Icons';

interface NavGroup {
  id: string;
  zh: string;
  en: string;
  items: Array<{
    to: string;
    zh: string;
    en: string;
    matchPaths: string[];
    icon: (props: { size?: number }) => React.ReactElement;
  }>;
}

const NAV_GROUPS: NavGroup[] = [
  {
    id: 'desk',
    zh: '量化工作台',
    en: 'Markets & Desk',
    items: [
      { to: '/', zh: '戰情總覽', en: 'Overview', matchPaths: ['/'], icon: IconHome },
      { to: '/signals', zh: '訊號中心', en: 'Signals', matchPaths: ['/signals'], icon: IconRadar },
      { to: '/charts', zh: '2K 量化生圖', en: '2K Chart Studio', matchPaths: ['/charts'], icon: IconCandles },
    ],
  },
  {
    id: 'quant',
    zh: '執行與研究',
    en: 'Portfolio & Quant',
    items: [
      { to: '/execution', zh: '執行與配置', en: 'Execution & Alloc', matchPaths: ['/execution'], icon: IconSliders },
      {
        to: '/research',
        zh: '績效與研究',
        en: 'Research & Perf',
        matchPaths: ['/research', '/performance', '/strat-health', '/walkforward', '/factors'],
        icon: IconActivity,
      },
    ],
  },
  {
    id: 'infra',
    zh: '維運基礎設施',
    en: 'Infrastructure',
    items: [
      {
        to: '/ops',
        zh: '系統維運',
        en: 'System Ops',
        matchPaths: ['/ops', '/command', '/health'],
        icon: IconServer,
      },
    ],
  },
];

/**
 * Stripe Dashboard x Apple macOS Sidebar Rail.
 * Persistent 232px workspace navigation on desktop; compact mobile drawer < 960px.
 */
export default function NavBar() {
  const [mobileOpen, setMobileOpen] = useState(false);
  const { pathname } = useLocation();
  const { isEn, setLang, t } = useLocale();
  const { theme, toggle } = useTheme();

  const isTabActive = (matchPaths: string[]) =>
    matchPaths.includes('/') ? pathname === '/' : matchPaths.includes(pathname);

  const openSpotlight = () => {
    window.dispatchEvent(new CustomEvent(OPEN_COMMAND_PALETTE_EVENT));
  };

  const isMac =
    typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || '');
  const kbdShortcut = isMac ? '⌘K' : 'Ctrl K';

  return (
    <aside className="app-sidebar" aria-label={t('工作區側邊導覽', 'Workspace Sidebar')}>
      <div className="sidebar-brand-row">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
              <rect x="2" y="2" width="20" height="20" rx="2.5" stroke="currentColor" strokeWidth="1.5" />
              <path d="M2 15.5h20" stroke="currentColor" strokeWidth="1.1" strokeOpacity="0.35" />
              <path d="M6.5 13.5 10 9.5l3.2 2.4L17.5 6.5" stroke="var(--brand)" strokeWidth="1.9" strokeLinecap="square" strokeLinejoin="miter" />
              <rect x="6" y="18" width="12" height="1.5" fill="currentColor" fillOpacity="0.65" />
            </svg>
          </span>
          <div className="brand-stack">
            <span className="brand-name">{t('Nexus QuantOS', 'Nexus QuantOS')}</span>
            <span className="brand-sub">{t('機構量化戰情室', 'COMMAND CENTER')}</span>
          </div>
        </div>
        <span className="brand-version">v2.2.0</span>

        <button
          type="button"
          className="nav-burger"
          aria-label={t('切換導覽選單', 'Toggle Navigation Menu')}
          aria-expanded={mobileOpen}
          aria-controls="sidebar-nav-body"
          onClick={() => setMobileOpen((o) => !o)}
        >
          <span className="burger-bar" />
          <span className="burger-bar" />
          <span className="burger-bar" />
        </button>
      </div>

      <div id="sidebar-nav-body" className={`sidebar-body${mobileOpen ? ' is-open' : ''}`}>
        <button
          type="button"
          className="sidebar-search"
          onClick={openSpotlight}
          aria-label={t('開啟快速指令與搜尋面板 (Ctrl+K)', 'Open Quick Command Palette (Ctrl+K)')}
        >
          <IconSearch size={13.5} />
          <span>{t('快速搜尋標的...', 'Jump to ticker...')}</span>
          <span className="kbd-hint">{kbdShortcut}</span>
        </button>

        <nav className="sidebar-nav" aria-label={t('主導覽', 'Primary')}>
          {NAV_GROUPS.map((group) => (
            <div key={group.id} className="sidebar-group">
              <div className="sidebar-group-title">{t(group.zh, group.en)}</div>
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.to === '/'}
                    onClick={() => setMobileOpen(false)}
                    className={() => `sidebar-link${isTabActive(item.matchPaths) ? ' active' : ''}`}
                  >
                    <Icon size={15} />
                    <span>{t(item.zh, item.en)}</span>
                  </NavLink>
                );
              })}
            </div>
          ))}

          <div className="sidebar-group">
            <div className="sidebar-group-title">{t('獨立終端', 'Workstation')}</div>
            <a href={`/market?lang=${isEn ? 'en' : 'zh-TW'}`} className="sidebar-link sidebar-link-ext">
              <IconActivity size={15} />
              <span>{t('全台股行情', 'Taiwan market')}</span>
              <IconArrowUpRight size={13} style={{ marginLeft: 'auto', opacity: 0.6 }} />
            </a>
            <a href={`/market?lang=${isEn ? 'en' : 'zh-TW'}#data`} className="sidebar-link sidebar-link-ext">
              <IconActivity size={15} />
              <span>{t('資料中心', 'Data Center')}</span>
              <IconArrowUpRight size={13} style={{ marginLeft: 'auto', opacity: 0.6 }} />
            </a>
            <a
              href={`/decision?lang=${isEn ? 'en' : 'zh-TW'}`}
              target="_blank"
              rel="noopener noreferrer"
              className="sidebar-link sidebar-link-ext"
            >
              <IconCandles size={15} />
              <span>{t('收盤研究報告', 'Closing report')}</span>
              <IconArrowUpRight size={13} style={{ marginLeft: 'auto', opacity: 0.6 }} />
            </a>
            <a
              href={`/terminal?lang=${isEn ? 'en' : 'zh-TW'}`}
              target="_blank"
              rel="noopener noreferrer"
              className="sidebar-link sidebar-link-ext"
            >
              <IconTerminal size={15} />
              <span>{t('台股四分割終端', 'Trading Terminal')}</span>
              <IconArrowUpRight size={13} style={{ marginLeft: 'auto', opacity: 0.6 }} />
            </a>
          </div>
        </nav>

        <div className="sidebar-dock">
          <div className="segmented-ctrl" role="group" aria-label={t('介面語系', 'Interface Language')}>
            <button
              type="button"
              className={`seg-btn${isEn ? ' active' : ''}`}
              aria-pressed={isEn}
              onClick={() => setLang('en')}
            >
              EN
            </button>
            <button
              type="button"
              className={`seg-btn${!isEn ? ' active' : ''}`}
              aria-pressed={!isEn}
              onClick={() => setLang('zh-TW')}
            >
              繁中
            </button>
          </div>

          <button
            type="button"
            className="dock-theme-btn"
            onClick={toggle}
            aria-label={t(
              `切換外觀主題，目前為${theme === 'dark' ? '深色' : '淺色'}模式`,
              `Switch appearance (current: ${theme})`,
            )}
            title={theme === 'dark' ? t('切換為淺色外觀', 'Light Appearance') : t('切換為深色外觀', 'Dark Appearance')}
          >
            {theme === 'dark' ? <IconSun size={14} /> : <IconMoon size={14} />}
            <span>{theme === 'dark' ? t('淺色', 'Light') : t('深色', 'Dark')}</span>
          </button>
        </div>
      </div>
    </aside>
  );
}
