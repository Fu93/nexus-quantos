import { lazy, Suspense } from 'react';
import { Routes, Route, Navigate } from 'react-router-dom';
import StatusBar from './components/StatusBar';
import NavBar from './components/NavBar';
import { ThemeProvider } from './theme/useTheme';
import { LocaleProvider, useLocale } from './i18n/useLocale';
import { ToastProvider } from './components/Toast';
import ApiTokenModal from './components/ApiTokenModal';
import ErrorBoundary from './components/ErrorBoundary';
// 首頁保持 eager：首屏立即渲染，避免等待 chunk 下載
import Overview from './pages/Overview';

// 其餘頁面全部 lazy-load：僅在進入該路由時才動態下載對應 chunk
const Signals = lazy(() => import('./pages/Signals'));
const ChartStudio = lazy(() => import('./pages/ChartStudio'));
const Execution = lazy(() => import('./pages/Execution'));
const ResearchHub = lazy(() => import('./pages/ResearchHub'));
const OpsHub = lazy(() => import('./pages/OpsHub'));

function PageLoader() {
  const { t } = useLocale();
  return <div className="loading-placeholder">{t('載入中...', 'Loading...')}</div>;
}

export default function App() {
  return (
    <ThemeProvider>
      <LocaleProvider>
        <ToastProvider>
          <StatusBar />
          <NavBar />
          <ApiTokenModal />
          <ErrorBoundary>
            <Suspense fallback={<PageLoader />}>
              <Routes>
                <Route path="/" element={<Overview />} />
                <Route path="/signals" element={<Signals />} />
                <Route path="/charts" element={<ChartStudio />} />
                <Route path="/execution" element={<Execution />} />
                <Route path="/research" element={<ResearchHub defaultTab="performance" />} />
                <Route path="/ops" element={<OpsHub defaultTab="command" />} />
                {/* 舊路由完全向下相容 */}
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
          <div className="footer-note">
            Nexus QuantOS v2.1.0 · Fail-Closed Quantitative Research, OMS &amp; Terminal · Powered by FastAPI + DuckDB + SQLite
          </div>
        </ToastProvider>
      </LocaleProvider>
    </ThemeProvider>
  );
}
