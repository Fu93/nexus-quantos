import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { DataProvider } from './store/DataProvider';
import App from './App';
import './styles/global.css';
import './styles/desk.css';

// BrowserRouter：與 FastAPI views.py SPA_ROUTES 完整對齊，支援乾淨深層連結 (/signals, /charts, /research, /ops)
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <DataProvider>
        <App />
      </DataProvider>
    </BrowserRouter>
  </StrictMode>,
);