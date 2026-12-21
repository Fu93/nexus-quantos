import { useState } from 'react';
import { NavLink } from 'react-router-dom';

const MAIN_TABS = [
  { to: '/', label: '戰情總覽' },
  { to: '/signals', label: '訊號中心' },
  { to: '/charts', label: '2K 量化生圖' },
  { to: '/performance', label: '績效與歸因' },
  { to: '/strat-health', label: '策略健康度' },
  { to: '/execution', label: '執行追蹤' },
  { to: '/command', label: '控制中心' },
];

const ENG_TABS = [
  { to: '/health', label: '系統健康' },
  { to: '/walkforward', label: 'Walk-Forward' },
  { to: '/factors', label: '因子研究' },
];

export default function NavBar() {
  const [open, setOpen] = useState(false);

  const closeOnNav = () => setOpen(false);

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
              className={({ isActive }) => `tab${isActive ? ' active' : ''}`}
            >
              {t.label}
            </NavLink>
          ))}
        </div>

        <div className="tabs-eng">
          <span className="eyebrow">工程層</span>
          {ENG_TABS.map((t) => (
            <NavLink
              key={t.to}
              to={t.to}
              onClick={closeOnNav}
              className={({ isActive }) => `eng-link${isActive ? ' active' : ''}`}
            >
              {t.label}
            </NavLink>
          ))}
          <a
            href="/terminal"
            target="_blank"
            rel="noopener noreferrer"
            className="eng-link"
            style={{ color: 'var(--amber-terminal, #ffb000)', borderColor: 'var(--amber-terminal, #ffb000)', fontWeight: 600 }}
            title="開啟台灣彭博工作台 (主力穿透與多螢幕衛星視窗)"
          >
            [彭博終端]
          </a>
        </div>
      </div>

      {/* 窄螢幕折疊面板 */}
      {open && (
        <div className="nav-menu" id="nav-menu">
          <div className="nav-menu-section">
            <div className="nav-menu-title">主功能</div>
            {MAIN_TABS.map((t) => (
              <NavLink
                key={t.to}
                to={t.to}
                end={t.to === '/'}
                onClick={closeOnNav}
                className={({ isActive }) => `nav-menu-item${isActive ? ' active' : ''}`}
              >
                {t.label}
              </NavLink>
            ))}
          </div>
          <div className="nav-menu-section">
            <div className="nav-menu-title">工程層</div>
            {ENG_TABS.map((t) => (
              <NavLink
                key={t.to}
                to={t.to}
                onClick={closeOnNav}
                className={({ isActive }) => `nav-menu-item${isActive ? ' active' : ''}`}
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
