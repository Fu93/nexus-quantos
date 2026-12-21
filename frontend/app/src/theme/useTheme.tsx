// ============================================================
// Theme 切換 — 最小骨架，未來可擴充為多主題。
// 預設偏好：深色（Nexus QuantOS 預設深色主題）。
// 持久化：localStorage['twq-theme'] → 'dark' | 'light'
// 系統偏好：prefers-color-scheme（僅在無 localStorage 時使用）
// ============================================================
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';

export type ThemeMode = 'dark' | 'light';

interface ThemeContextValue {
  theme: ThemeMode;
  toggle: () => void;
  setTheme: (t: ThemeMode) => void;
}

const ThemeContext = createContext<ThemeContextValue>({
  theme: 'dark',
  toggle: () => {},
  setTheme: () => {},
});

const STORAGE_KEY = 'twq-theme';
const DASH_STORAGE_KEY = 'dash_theme';

function initialTheme(): ThemeMode {
  try {
    const saved = (localStorage.getItem(STORAGE_KEY) || localStorage.getItem(DASH_STORAGE_KEY)) as ThemeMode | null;
    if (saved === 'dark' || saved === 'light') return saved;
  } catch { /* ignore */ }
  return 'dark';
}

function broadcastTheme(mode: ThemeMode) {
  try {
    if (typeof BroadcastChannel !== 'undefined') {
      const bc = new BroadcastChannel('twq_theme_sync');
      bc.postMessage(mode);
      bc.close();
    }
  } catch { /* ignore */ }
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<ThemeMode>(initialTheme);

  useEffect(() => {
    const root = document.documentElement;
    root.classList.remove('theme-light', 'theme-dark');
    root.classList.add(theme === 'light' ? 'theme-light' : 'theme-dark');
    root.setAttribute('data-theme', theme);
    try {
      localStorage.setItem(STORAGE_KEY, theme);
      localStorage.setItem(DASH_STORAGE_KEY, theme);
    } catch { /* ignore */ }
  }, [theme]);

  // 跨分頁與多螢幕視窗即時廣播同步 (BroadcastChannel + storage event)
  useEffect(() => {
    let bc: BroadcastChannel | null = null;
    try {
      if (typeof BroadcastChannel !== 'undefined') {
        bc = new BroadcastChannel('twq_theme_sync');
        bc.onmessage = (ev) => {
          if (ev.data === 'light' || ev.data === 'dark') {
            setThemeState(ev.data);
          }
        };
      }
    } catch { /* ignore */ }

    const onStorage = (e: StorageEvent) => {
      if ((e.key === STORAGE_KEY || e.key === DASH_STORAGE_KEY) && (e.newValue === 'light' || e.newValue === 'dark')) {
        setThemeState(e.newValue);
      }
    };
    window.addEventListener('storage', onStorage);

    return () => {
      window.removeEventListener('storage', onStorage);
      bc?.close();
    };
  }, []);

  const setTheme = useCallback((t: ThemeMode) => {
    setThemeState(t);
    broadcastTheme(t);
  }, []);

  const toggle = useCallback(() => {
    setThemeState((prev) => {
      const next = prev === 'dark' ? 'light' : 'dark';
      broadcastTheme(next);
      return next;
    });
  }, []);

  return (
    <ThemeContext.Provider value={{ theme, toggle, setTheme }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}

/** ECharts 顏色配置輔助函式：確保圖表在深淺色模式下皆具備優良可讀性與對比度 */
export function getChartThemeColors(theme: ThemeMode) {
  const isDark = theme === 'dark';
  return {
    splitLine: isDark ? 'rgba(255, 255, 255, 0.08)' : 'rgba(0, 0, 0, 0.06)',
    axisLabel: isDark ? '#8b949e' : '#5a6270',
    legendText: isDark ? '#c9d1d9' : '#23272e',
    tooltipBg: isDark ? '#161b22' : '#ffffff',
    tooltipBorder: isDark ? '#30363d' : '#e9eaed',
    tooltipText: isDark ? '#ffffff' : '#14161a',
  };
}
