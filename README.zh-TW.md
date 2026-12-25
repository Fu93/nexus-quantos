# Nexus QuantOS

[English](README.md) | **繁體中文**

**市場無關、Fail-Closed 機構級量化研究、多資產 OMS 與彭博風格四象限終端平台**  
*（以台灣證交所 TWSE／櫃買 TPEx／期交所 TAIFEX 嚴苛微觀結構法規與加密永續合約作為參考實作）*

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![DuckDB + Polars](https://img.shields.io/badge/Lakehouse-DuckDB%20%2B%20Polars-FFF000?logo=duckdb&logoColor=black)
![React 19 + TS](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TS%205.8-61DAFB?logo=react&logoColor=black)
![Offline Tests](https://img.shields.io/badge/Tests-1%2C155%2B%20Offline%20Passing-brightgreen)
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Fu93/nexus-quantos/blob/main/examples/nexus_quantos_tour.ipynb)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

---

## 核心工程亮點

1. **多資產 OMS、密碼學雜湊稽核日誌與 2,000 步屬性模糊測試（`core/oms/`）**：單向狀態機（FSM）、原子超額成交攔截（`OVERFILL_GUARD`）、裸賣與零股融券/回補禁令、90% 融券保證金凍結、TAIFEX 期貨 `<100%` 追繳與 `<25%` 強制斷頭、**SHA-256 不可竄改稽核鏈（`/api/terminal/oms/audit_journal`）**、以及 Almgren–Chriss HJB 最佳執行切單與 Hamilton 整數守恆。
2. **可插拔全球市場微觀結構註冊表與法定 PIT（`core/market_spec.py`、`core/pit_engine.py`）**：統一抽象 `TWSE`（現股 `0.30%` / ETF `0.10%` / 當沖 `0.15%` / 期貨雙邊 `0.002%`）、`LSE`（買方 `0.50%` SDRT 印花稅 + £1 PTM levy）、`US`（RegNMS 分段跳動 + SEC Sec. 31 + FINRA TAF）與 `BINANCE_PERP`，並透過 `/api/market/specs` 與 `/api/market/friction_quote` 即時暴露；台股財報嚴格遵守證交法第 36 條零前視過濾。
3. **反作弊 T+1 回測、HRP 階層風險平價與 Purged-CV ML 管線（`core/hrp_optimizer.py`、`tools/train_alpha_model.py`）**：`T+1` 開盤進場、`sl_first` 保守碰撞與 `sum(pnl_net) == Δequity` 精確對帳；整合 **Hierarchical Risk Parity (López de Prado 2016)** 與 Black–Litterman KKT 有界單純形並排對照、Bailey & López de Prado (2014) 非正態 DSR/PSR，以及可重現的 **Combinatorial Purged CV** 訓練腳本與模型血統過期告警。
4. **雙介面零 CDN 架構（React 19 戰情室＋四象限彭博終端＋2K 雙軌生圖）**：
   - **四象限彭博終端 (`/terminal`)**：FDC3 跨象限連動、K 線／AVWAP、微結構籌碼穿透、PIT 營收雷達與 SLSQP 執行台。
   - **React 19 戰情室 (`/`)**：6 大整合樞紐（戰情總覽、訊號中心、2K 量化生圖、執行與配置、績效與研究、系統維運），支援一鍵 **`[EN / 繁中]`** 介面切換（亦支援 `?lang=en`）與深淺主題。
   - **雙軌 2K 量化生圖 (`/charts` 與終端 `<代碼> 2K`)**：同時產出 ~2K 高解析度三面板 PNG 與 100% 離線 TradingView Lightweight Charts v5.2.1 互動儀表板。
5. **Fail-Closed 資安與自動化 CI 門檻**：純 ASGI 雙層認證（本機 loopback 零摩擦、對外綁定無 token 直接拒啟）、全庫 0 處 `ssl.CERT_NONE`、0 處原始 `sqlite3.connect`、0 處 `pickle.load`/`eval`/`exec`、8 道 CI 靜態棘輪與 1,130+ 項離線自動化測試。

---

## 快速體驗

### 1. 15 秒離線五大支柱全鏈路實測（免開伺服器、免安裝資料庫）

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[web,dev]"

# 依序實測：T+1 回測 -> DSR -> 日期對齊 Black-Litterman -> Almgren-Chriss OMS -> 2K 生圖
python examples/quickstart_flagship_tour.py
```

### 2. 啟動完整戰情室與四象限彭博終端（官方凍結示範快照）

```bash
# 種入 12 檔真實 TWSE 歷史日線 + TAIEX + 引擎實算回測與因子快照
python scripts/seed_demo_snapshot.py

# 啟動 FastAPI + 四象限終端 + React 19 SPA
python main.py serve --host 127.0.0.1 --port 8501
```

瀏覽器開啟：
- **React 19 戰情室**：`http://127.0.0.1:8501/`（英文介面：`http://127.0.0.1:8501/?lang=en`）
- **四象限彭博終端**：`http://127.0.0.1:8501/terminal?symbol=2330`
- **2K 量化生圖工作坊**：`http://127.0.0.1:8501/charts`

*（隨時執行 `python scripts/seed_demo_snapshot.py --clean` 即可還原乾淨的 fail-closed 冷啟動狀態。）*

### 3. Docker Compose 一鍵示範模式

```bash
# macOS / Linux:
export QUANTOS_API_TOKEN="your-secret-token"
# Windows PowerShell:
# $env:QUANTOS_API_TOKEN = "your-secret-token"

docker compose --profile demo up --build quantos-demo
```

---

## 深入技術文件

- [英文完整主頁 (README.md)](README.md) · [可重現量化基準報告 (BENCHMARK_REPORT.md)](docs/BENCHMARK_REPORT.md)
- [系統架構圖與模組說明 (ARCHITECTURE.md)](docs/ARCHITECTURE.md) · [五大金融不變量 (INVARIANTS.md)](docs/INVARIANTS.md)
- [維運與容器部署手冊 (OPERATIONS.md)](docs/OPERATIONS.md) · [資料庫綱要 (db_schema.md)](docs/db_schema.md)
- [安全回報政策 (SECURITY.md)](SECURITY.md) · [貢獻指南 (CONTRIBUTING.md)](CONTRIBUTING.md) · [學術文獻引用 (CITATION.cff)](CITATION.cff)
