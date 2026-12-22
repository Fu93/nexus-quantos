import { useState } from 'react';
import { NavLink, useLocation } from 'react-router-dom';

const MAIN_TABS = [
  { to: '/', label: '戰情總覽', matchPaths: ['/'] },
  { to: '/signals', label: '訊號中心', matchPaths: ['/signals'] },
  { to: '/charts', label: '2K 量化生圖', matchPaths: ['/charts'] },
  { to: '/execution', label: '執行與配置', matchPaths: ['/execution'] },
  {
    to: '/research',
    label: '績效與研究',
    matchPaths: ['/research', '/performance', '/strat-health', '/walkforward', '/factors'],
  },
  {
    to: '/ops',
    label: '系統維運',
    matchPaths: ['/ops', '/command', '/health'],
  },
];

export default function NavBar() {
  const [open, setOpen] = useState(false);
  const { pathname } = useLocation();

  const closeOnNav = () => setOpen(false);
  const isTabActive = (matchPaths: string[]) =>
    matchPaths.includes('/') ? pathname === '/' : matchPaths.includes(pathname);

  return (
    <div className="nav-wrap">
      <div className="nav-row">
        {/* 漢堡按鈕 — 僅在窄螢幕顯示 */}
        <button
          className="nav-burger"
          aria-label="切換導覽選單"
          aria-expanded={open}
          aria-controls="nav-menu"
          onClick={() => setOpen((o) => !o)}
        >
          <span className="burger-bar" />
          <span className="burger-bar" />
          <span className="burger-bar" />
        </button>

        <div className="tabs">
          {MAIN_TABS.map((t) => (
            <NavLink
              key={t.to}
              to={t.to}
              end={t.to === '/'}
              onClick={closeOnNav}
              className={() => `tab${isTabActive(t.matchPaths) ? ' active' : ''}`}
            >
              {t.label}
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
            title="開啟台灣彭博工作台 (四象限盤口、主力穿透與多螢幕衛星視窗)"
          >
            [彭博終端]
          </a>
        </div>
      </div>

      {/* 窄螢幕折疊選單 */}
      {open && (
        <div className="nav-menu" id="nav-menu">
          <div className="nav-menu-section">
            <div className="nav-menu-title">主導覽</div>
            {MAIN_TABS.map((t) => (
              <NavLink
                key={t.to}
                to={t.to}
                end={t.to === '/'}
                onClick={closeOnNav}
                className={() => `nav-menu-item${isTabActive(t.matchPaths) ? ' active' : ''}`}
              >
                {t.label}
              </NavLink>
            ))}
            <a
              href="/terminal"
              target="_blank"
              rel="noopener noreferrer"
              className="nav-menu-item"
              style={{ color: 'var(--amber-terminal, #ffb000)', fontWeight: 600 }}
            >
              [彭博終端工作台]
            </a>
          </div>
        </div>
      )}
    </div>
  );
}
