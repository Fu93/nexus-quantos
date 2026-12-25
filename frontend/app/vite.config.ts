import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 建置輸出至 frontend/dist，由 FastAPI 直接掛載（非 Vite dev server）。
// dev 模式走 5173，透過 app.py 的 CORS 與後端通訊。
export default defineConfig({
  plugins: [react()],
  base: '/',
  build: {
    outDir: '../dist',
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 800,
    rollupOptions: {
      output: {
        // 手動拆 chunk：將大體積第三方庫獨立成各自 chunk，瀏覽器可長期快取
        // （vendor 不變時 hash 不變），並配合頁面 lazy-load 讓首屏只載入必要代碼。
        manualChunks(id) {
          if (id.includes('node_modules')) {
            if (id.includes('echarts') || id.includes('zrender')) return 'echarts';
            if (
              id.includes('react-router') ||
              id.includes('react-dom') ||
              id.includes('scheduler')
            ) {
              return 'react-vendor';
            }
            return 'vendor';
          }
        },
      },
    },
  },
  server: {
    port: 5173,
    strictPort: true,
  },
});
