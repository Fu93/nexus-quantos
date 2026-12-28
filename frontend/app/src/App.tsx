import { lazy, Suspense } from 'react';
import { Routes, Route, Navigate } from 'react-router-dom';
import StatusBar from './components/StatusBar';
import NavBar from './components/NavBar';
import CommandPalette from './components/CommandPalette';
import { ThemeProvider } from './theme/useTheme';
import { LocaleProvider, useLocale } from './i18n/useLocale';
import { ToastProvider } from './components/Toast';
import ApiTokenModal from './components/ApiTokenModal';
import ErrorBoundary from './components/ErrorBoundary';
import Overview from './pages/Overview';

const Signals = lazy(() => import('./pages/Signals'));
const ChartStudio = lazy(() => import('./pages/ChartStudio'));
const Execution = lazy(() => import('./pages/Execution'));
const ResearchHub = lazy(() => import('./pages/ResearchHub'));
const OpsHub = lazy(() => import('./pages/OpsHub'));

function PageLoader() {
  const { t } = useLocale();
  return <div className="loading-placeholder">{t('載入工作區...', 'Loading workspace...')}</div>;
}

function ProductFooter() {
  const { t } = useLocale();
  return <footer className="footer-note">
    <span>Nexus QuantOS v2.2.0 · {t('台股行情、量化研究與模擬交易', 'Taiwan markets, research and paper trading')}</span>
    <span className="mono">FastAPI · DuckDB · SQLite</span>
  </footer>;
}

export default function App() {
  return (
    <ThemeProvider>
      <LocaleProvider>
        <ToastProvider>
          <a href="#main-content" className="skip-link visually-hidden">
            Skip to main content
          </a>
          <div className="app-shell">
            <NavBar />
            <div className="app-workspace">
              <StatusBar />
              <CommandPalette />
              <ApiTokenModal />
              <main id="main-content" className="app-main" tabIndex={-1}>
                <ErrorBoundary>
                  <Suspense fallback={<PageLoader />}>
                    <Routes>
                      <Route path="/" element={<Overview />} />
                      <Route path="/signals" element={<Signals />} />
                      <Route path="/charts" element={<ChartStudio />} />
                      <Route path="/execution" element={<Execution />} />
                      <Route path="/research" element={<ResearchHub defaultTab="performance" />} />
                      <Route path="/ops" element={<OpsHub defaultTab="health" />} />
                      <Route path="/performance" element={<ResearchHub defaultTab="performance" />} />
                      <Route path="/strat-health" element={<ResearchHub defaultTab="strat-health" />} />
                      <Route path="/walkforward" element={<ResearchHub defaultTab="walkforward" />} />
                      <Route path="/factors" element={<ResearchHub defaultTab="factors" />} />
                      <Route path="/command" element={<OpsHub defaultTab="command" />} />
                      <Route path="/health" element={<OpsHub defaultTab="health" />} />
                      <Route path="*" element={<Navigate to="/" replace />} />
                    </Routes>
                  </Suspense>
                </ErrorBoundary>
              </main>
              <ProductFooter />
            </div>
          </div>
        </ToastProvider>
      </LocaleProvider>
    </ThemeProvider>
  );
}
