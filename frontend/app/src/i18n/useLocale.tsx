import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';

export type Locale = 'zh-TW' | 'en';

interface LocaleContextValue {
  lang: Locale;
  isEn: boolean;
  setLang: (next: Locale) => void;
  toggleLang: () => void;
  t: (zh: string, en: string) => string;
}

const STORAGE_KEY = 'nexus_quantos_lang';

function resolveInitialLocale(): Locale {
  try {
    const params = new URLSearchParams(window.location.search);
    const q = (params.get('lang') || '').trim().toLowerCase();
    if (q === 'en' || q === 'en-us' || q === 'en-gb') return 'en';
    if (q === 'zh' || q === 'zh-tw') return 'zh-TW';
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === 'en' || saved === 'zh-TW') return saved;
    const navLang = (window.navigator?.language || '').trim().toLowerCase();
    if (navLang) {
      return navLang.startsWith('zh') ? 'zh-TW' : 'en';
    }
  } catch {
    // fallback safely
  }
  return 'en';
}

const LocaleContext = createContext<LocaleContextValue>({
  lang: 'zh-TW',
  isEn: false,
  setLang: () => undefined,
  toggleLang: () => undefined,
  t: (zh) => zh,
});

export function LocaleProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Locale>(resolveInitialLocale);

  useEffect(() => {
    document.documentElement.lang = lang;
    try {
      window.localStorage.setItem(STORAGE_KEY, lang);
    } catch {
      // ignore storage quota / private mode errors
    }
  }, [lang]);

  const setLang = useCallback((next: Locale) => setLangState(next), []);
  const toggleLang = useCallback(() => {
    setLangState((prev) => (prev === 'en' ? 'zh-TW' : 'en'));
  }, []);
  const t = useCallback((zh: string, en: string) => (lang === 'en' ? en : zh), [lang]);

  const value = useMemo<LocaleContextValue>(
    () => ({ lang, isEn: lang === 'en', setLang, toggleLang, t }),
    [lang, setLang, toggleLang, t],
  );

  return <LocaleContext.Provider value={value}>{children}</LocaleContext.Provider>;
}

export function useLocale(): LocaleContextValue {
  return useContext(LocaleContext);
}
