import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { HashRouter } from 'react-router-dom';
import { DataProvider } from './store/DataProvider';
import App from './App';
import './styles/global.css';

// HashRouter：FastAPI 僅在 / 提供靜態檔，hash 路由可無需伺服器 fallback 直接深層連結
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <HashRouter>
      <DataProvider>
        <App />
      </DataProvider>
    </HashRouter>
  </StrictMode>,
);