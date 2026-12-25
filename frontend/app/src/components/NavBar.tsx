import { useState } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { useLocale } from '../i18n/useLocale';

const MAIN_TABS = [
  { to: '/', zh: '戰情總覽', en: 'Overview', matchPaths: ['/'] },
  { to: '/signals', zh: '訊號中心', en: 'Signals', matchPaths: ['/signals'] },
  { to: '/charts', zh: '2K 量化生圖', en: '2K Chart Studio', matchPaths: ['/charts'] },
  { to: '/execution', zh: '執行與配置', en: 'Execution & Alloc', matchPaths: ['/execution'] },
  {
    to: '/research',
    zh: '績效與研究',
    en: 'Research & Perf',
    matchPaths: ['/research', '/performance', '/strat-health', '/walkforward', '/factors'],
  },
  {
    to: '/ops',
    zh: '系統維運',
    en: 'System Ops',
    matchPaths: ['/ops', '/command', '/health'],
  },
];

export default function NavBar() {
  const [open, setOpen] = useState(false);
  const { pathname } = useLocation();
  const { t } = useLocale();

  const closeOnNav = () => setOpen(false);
  const isTabActive = (matchPaths: string[]) =>
    matchPaths.includes('/') ? pathname === '/' : matchPaths.includes(pathname);

  return (
    <div className="nav-wrap">
      <div className="nav-row">
        {/* 漢堡按鈕 — 僅在窄螢幕顯示 */}
        <button
          className="nav-burger"
          aria-label={t('切換導覽選單', 'Toggle Navigation Menu')}
          aria-expanded={open}
          aria-controls="nav-menu"
          onClick={() => setOpen((o) => !o)}
        >
          <span className="burger-bar" />
          <span className="burger-bar" />
          <span className="burger-bar" />
        </button>

        <div className="tabs">
          {MAIN_TABS.map((tab) => (
            <NavLink
              key={tab.to}
              to={tab.to}
              end={tab.to === '/'}
              onClick={closeOnNav}
              className={() => `tab${isTabActive(tab.matchPaths) ? ' active' : ''}`}
            >
              {t(tab.zh, tab.en)}
            </NavLink>
          ))}
        </div>

        <div className="tabs-eng">
          <a
            href="/terminal"
            target="_blank"
            rel="noopener noreferrer"
            className="eng-link"
            style={{
              color: 'var(--amber-terminal, #ffb000)',
              borderColor: 'var(--amber-terminal, #ffb000)',
              fontWeight: 600,
            }}
            title={t(
              '開啟台灣彭博工作台 (四象限盤口、主力穿透與多螢幕衛星視窗)',
              'Launch 4-Tile Institutional Terminal (Microstructure, PIT Radar & Multi-Monitor Pop-out)',
            )}
          >
            {t('[彭博終端]', '[4-Tile Terminal]')}
          </a>
        </div>
      </div>

      {/* 窄螢幕折疊選單 */}
      {open && (
        <div className="nav-menu" id="nav-menu">
          <div className="nav-menu-section">
            <div className="nav-menu-title">{t('主導覽', 'Navigation')}</div>
            {MAIN_TABS.map((tab) => (
              <NavLink
                key={tab.to}
                to={tab.to}
                end={tab.to === '/'}
                onClick={closeOnNav}
                className={() => `nav-menu-item${isTabActive(tab.matchPaths) ? ' active' : ''}`}
              >
                {t(tab.zh, tab.en)}
              </NavLink>
            ))}
            <a
              href="/terminal"
              target="_blank"
              rel="noopener noreferrer"
              className="nav-menu-item"
              style={{ color: 'var(--amber-terminal, #ffb000)', fontWeight: 600 }}
            >
              {t('[彭博終端工作台]', '[4-Tile Terminal]')}
            </a>
          </div>
        </div>
      )}
    </div>
  );
}
