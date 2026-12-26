# Nexus QuantOS

[English](README.md) | **繁體中文**

**市場無關、Fail-Closed 機構級量化研究、多資產 OMS 與彭博風格四象限終端平台**  
*（以台灣證交所 TWSE／櫃買 TPEx／期交所 TAIFEX 嚴苛微觀結構、倫敦證交所 LSE SDRT、美股 RegNMS 與加密永續合約作為參考實作）*

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml)
[![Interactive Showcase](https://img.shields.io/badge/Live%20Showcase-GitHub%20Pages-f59e0b?logo=githubpages&logoColor=white)](https://fu93.github.io/nexus-quantos/)
![Python 3.12 | 3.13](https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![DuckDB + Polars](https://img.shields.io/badge/Lakehouse-DuckDB%20%2B%20Polars-FFF000?logo=duckdb&logoColor=black)
![React 19 + TS](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TS%205.8%20%2B%20Vitest-61DAFB?logo=react&logoColor=black)
![Offline Tests](https://img.shields.io/badge/Tests-1%2C190%2B%20Offline%20Passing-brightgreen)
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Fu93/nexus-quantos/blob/main/examples/nexus_quantos_tour.ipynb)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> **10 秒免安裝即時體驗：** 開啟 **[GitHub Pages 互動展示站](https://fu93.github.io/nexus-quantos/)**，直接操作內嵌 100% 離線 TradingView v5.2 全息圖表（`2330` 台積電）與 4 張實證量化基準圖表，或一鍵進入 **[Google Colab 7 大支柱實測筆記本](https://colab.research.google.com/github/Fu93/nexus-quantos/blob/main/examples/nexus_quantos_tour.ipynb)**。

---

## 核心工程亮點

1. **執行緒安全多資產 OMS、密碼學雜湊稽核日誌與 2,000 步屬性模糊測試（`core/oms/`）**：`RLock` 執行緒安全單向狀態機（FSM）、原子超額成交攔截（`OVERFILL_GUARD`）、裸賣與零股融券/回補禁令、90% 融券保證金凍結、TAIFEX 期貨 `<100%` 追繳與 `<25%` 強制斷頭、**支援重啟續鏈之 SHA-256 不可竄改稽核鏈（`/api/terminal/oms/audit_journal`）**，以及 Almgren–Chriss HJB 最佳執行切單與 Hamilton 整數守恆。
2. **可插拔全球市場微觀結構註冊表與法定 PIT（`core/market_spec.py`、`core/pit_engine.py`）**：統一抽象 `TWSE`（現股 `0.30%` / ETF `0.10%` / 當沖 `0.15%` / 期貨雙邊 `0.002%`）、`LSE`（買方 `0.50%` SDRT 印花稅 + £1 PTM levy）、`US`（RegNMS 分段跳動 + SEC Sec. 31 + FINRA TAF）與 `BINANCE_PERP`，直接掛載至 `PaperBrokerClient` 與 `/api/market/friction_quote`；台股財報嚴格遵守證交法第 36 條零前視過濾。
3. **反作弊 T+1 回測、HRP 階層風險平價與 Purged-CV ML 管線（`core/hrp_optimizer.py`、`tools/train_alpha_model.py`）**：`T+1` 開盤進場、`sl_first` 保守碰撞與 `sum(pnl_net) == Δequity` 精確對帳；整合 **Hierarchical Risk Parity (López de Prado 2016)** 與 Black–Litterman KKT 有界單純形並排對照（支援硬上限現金保留）、Bailey & López de Prado (2014) 非正態 DSR/PSR，以及可重現的 **Combinatorial Purged CV** 訓練腳本與即時 SHA-256 血統／過期告警。
4. **雙介面零 CDN 架構（React 19 戰情室＋四象限彭博終端＋2K 雙軌生圖）**：
   - **四象限彭博終端 (`/terminal`)**：FDC3 跨象限連動、固定釘選 `[POP]/[MAX]`、K 線／AVWAP、微結構籌碼穿透、PIT 營收雷達、BL vs HRP 並排優化與 SHA-256 稽核／全球費率帶。
   - **React 19 戰情室 (`/`)**：採用自託管離線 `IBM Plex` 字體與 **Swiss Quant Ledger × Graphite Instrument** 雙模設計（淺色紙本／深色石墨，支援 `?theme=light|dark`），嚴格隔離市場紅綠漲跌、空頭防禦琥珀色、衰減防護朱紅色與系統／SHA-256 鋼藍色語義；採左側常駐側邊導覽、原生 `<dialog>` **`Ctrl K / ⌘K` 快速指令面板**、區間歸零淨值與防禦空倉保護帶、動態曝險乘算矩陣、即時 OMS SHA-256 稽核鏈與 6 大整合樞紐，100% 雙語 **`EN | 繁中`**（`?lang=en`）與 Vitest 契約測試。
   - **雙軌 2K 量化生圖 (`/charts` 與終端 `<代碼> 2K`)**：同時產出 ~2K 高解析度三面板 PNG 與 100% 離線 TradingView Lightweight Charts v5.2.1 互動儀表板。
5. **Fail-Closed 資安防護與現代化 CI 門檻**：純 ASGI 雙層認證（本機 loopback 零摩擦、對外綁定無 token 直接拒啟、WebSocket 同源 CSWSH 檢查）、`SecurityHeadersMiddleware`（含 CSP / HSTS）、串流分塊 2 MiB 上限 (`413`)、Token-Bucket 限流 (`429`)、錯誤脫敏、Ruff 語法與資安稽核、7 道 CI 靜態棘輪、Vitest 前端測試與 **1,190+ 項離線測試（總計收集 1,245+ 項，Python 3.12 & 3.13 雙矩陣）**。

---

## 快速體驗

### 1. 15 秒離線七大支柱全鏈路實測（免開伺服器、免安裝資料庫）

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[web,dev]"

# 依序實測：T+1 回測 -> DSR -> BL vs HRP -> 全球 MarketSpec -> Almgren-Chriss OMS -> SHA-256 竄改偵測 -> 2K 生圖與離線 HTML5
python examples/quickstart_flagship_tour.py

# 統一 CLI（內建全球費率、HRP 配置與 OMS 雜湊稽核子命令）
quantos friction --market LSE --side BUY --price 25 --shares 4000
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos oms-audit
```

### 2. 啟動完整戰情室與四象限彭博終端（官方凍結示範快照）

```bash
# 種入 12 檔真實 TWSE 歷史日線 + TAIEX + 引擎實算回測與因子快照
python scripts/seed_demo_snapshot.py

# 全新 Clone 必做（frontend/dist 未入版控）：測試並建置 React 19 戰情室前端
cd frontend/app && npm ci && npm test && npm run build && cd ../..

# 啟動 FastAPI + 四象限終端 + React 19 SPA
quantos serve --host 127.0.0.1 --port 8501
```

瀏覽器開啟：
- **React 19 戰情室**：`http://127.0.0.1:8501/`（英文介面：`http://127.0.0.1:8501/?lang=en`）
- **四象限彭博終端**：`http://127.0.0.1:8501/terminal?symbol=2330`
- **2K 量化生圖工作坊**：`http://127.0.0.1:8501/charts`（英文 2K 圖表支援 `?lang=en`）
- **健康探針**：`/health`（免驗證存活探針與版本號）與 `/api/health`（完整資料健康、ML Purged-CV 血統與排程遙測）

*（隨時執行 `python scripts/seed_demo_snapshot.py --clean` 即可還原乾淨的 fail-closed 冷啟動狀態。）*

### 3. Docker Compose 一鍵示範與持久化部署

```bash
# macOS / Linux:
export QUANTOS_API_TOKEN="your-secret-token"
# Windows PowerShell:
# $env:QUANTOS_API_TOKEN = "your-secret-token"

# 示範模式（內建種入 12 檔真實 TWSE 數據）
docker compose --profile demo up --build quantos-demo

# 生產模式（strategy.db 透過 QUANTOS_STRATEGY_DB_PATH 持久化於 quantos-data 磁碟區）
docker compose up --build quantos-web
```

---

## 深入技術文件

- [GitHub Pages 免安裝互動展示站](https://fu93.github.io/nexus-quantos/) · [英文完整主頁 (README.md)](README.md) · [視覺化量化基準報告 (BENCHMARK_REPORT.md)](docs/BENCHMARK_REPORT.md)
- [系統架構圖與模組說明 (ARCHITECTURE.md)](docs/ARCHITECTURE.md) · [核心金融與資安不變量 (INVARIANTS.md)](docs/INVARIANTS.md)
- [維運與容器部署手冊 (OPERATIONS.md)](docs/OPERATIONS.md) · [資料庫綱要 (db_schema.md)](docs/db_schema.md)
- [安全回報政策 (SECURITY.md)](SECURITY.md) · [行為準則 (CODE_OF_CONDUCT.md)](CODE_OF_CONDUCT.md) · [貢獻指南 (CONTRIBUTING.md)](CONTRIBUTING.md) · [學術文獻引用 (CITATION.cff)](CITATION.cff) · [版本變更日誌 (CHANGELOG.md)](CHANGELOG.md)
