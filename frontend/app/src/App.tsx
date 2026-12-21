import { lazy, Suspense } from 'react';
import { Routes, Route, Navigate } from 'react-router-dom';
import StatusBar from './components/StatusBar';
import NavBar from './components/NavBar';
import { ThemeProvider } from './theme/useTheme';
import { ToastProvider } from './components/Toast';
import ErrorBoundary from './components/ErrorBoundary';
// 首頁保持 eager：首屏立即渲染，避免等待 chunk 下載
import Overview from './pages/Overview';

// 其餘頁面全部 lazy-load：僅在進入該路由時才動態下載對應 chunk，
// 縮小首屏 bundle 體積並加快初始載入。
const Signals = lazy(() => import('./pages/Signals'));
const ChartStudio = lazy(() => import('./pages/ChartStudio'));
const Performance = lazy(() => import('./pages/Performance'));
const StratHealth = lazy(() => import('./pages/StratHealth'));
const Execution = lazy(() => import('./pages/Execution'));
const CommandCenter = lazy(() => import('./pages/CommandCenter'));
const Health = lazy(() => import('./pages/Health'));
const Walkforward = lazy(() => import('./pages/Walkforward'));
const Factors = lazy(() => import('./pages/Factors'));

// 頁面 chunk 下載期間的佔位（與既有 .loading-placeholder 樣式一致）
function PageLoader() {
  return <div className="loading-placeholder">載入中...</div>;
}

export default function App() {
  return (
    <ThemeProvider>
      <ToastProvider>
        <StatusBar />
        <NavBar />
        <ErrorBoundary>
          <Suspense fallback={<PageLoader />}>
            <Routes>
              <Route path="/" element={<Overview />} />
              <Route path="/signals" element={<Signals />} />
              <Route path="/charts" element={<ChartStudio />} />
              <Route path="/performance" element={<Performance />} />
              <Route path="/strat-health" element={<StratHealth />} />
              <Route path="/execution" element={<Execution />} />
              <Route path="/command" element={<CommandCenter />} />
              <Route path="/health" element={<Health />} />
              <Route path="/walkforward" element={<Walkforward />} />
              <Route path="/factors" element={<Factors />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </ErrorBoundary>
        <div className="footer-note">
          Nexus QuantOS v1.0.0 · Fail-Closed Quantitative Research, OMS &amp; Terminal · Powered by FastAPI + DuckDB + SQLite
        </div>
      </ToastProvider>
    </ThemeProvider>
  );
}