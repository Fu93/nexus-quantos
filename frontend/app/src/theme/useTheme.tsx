// ============================================================
// Theme System — Stripe Dashboard x Apple HIG Dual-Mode Support
// Priority: ?theme=light|dark URL param > localStorage > prefers-color-scheme
// Cross-tab synced via BroadcastChannel + storage events.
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
    const q = new URLSearchParams(window.location.search).get('theme');
    if (q === 'light' || q === 'dark') return q;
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

/** ECharts adaptive palette aligned with Swiss Quant Ledger x Graphite Instrument */
export function getChartThemeColors(theme: ThemeMode) {
  const isDark = theme === 'dark';
  return {
    splitLine: isDark ? 'rgba(255, 255, 255, 0.068)' : 'rgba(18, 19, 22, 0.08)',
    zeroLine: isDark ? 'rgba(255, 255, 255, 0.22)' : 'rgba(18, 19, 22, 0.24)',
    axisLabel: isDark ? '#8b93a3' : '#666b75',
    legendText: isDark ? '#d4d8e0' : '#2a2d34',
    tooltipBg: isDark ? 'rgba(17, 20, 25, 0.96)' : 'rgba(255, 255, 255, 0.98)',
    tooltipBorder: isDark ? 'rgba(255, 255, 255, 0.14)' : 'rgba(18, 19, 22, 0.14)',
    tooltipText: isDark ? '#f2f3f5' : '#121316',
    primaryLine: isDark ? '#efb95f' : '#93420d',
    benchmarkLine: isDark ? '#87b5cd' : '#12628a',
    amberLine: isDark ? '#e5a93b' : '#9a6510',
    defenseArea: isDark ? 'rgba(99, 154, 182, 0.055)' : 'rgba(161, 82, 6, 0.075)',
    defenseText: isDark ? '#f59e0b' : '#a15206',
  };
}
