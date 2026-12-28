# Nexus QuantOS · Project map

[繁體中文](#繁體中文) · [Home](../README.md) · [Interactive demo](https://fu93.github.io/nexus-quantos/?lang=en)

## Start with a task

[Terminal](https://fu93.github.io/nexus-quantos/?lang=en&view=terminal#surfaces) · [Market](https://fu93.github.io/nexus-quantos/?lang=en&view=market#surfaces) · [Command Center](https://fu93.github.io/nexus-quantos/?lang=en&view=center#surfaces) · [Chart Studio](https://fu93.github.io/nexus-quantos/?lang=en&view=studio#surfaces) · [Research](https://fu93.github.io/nexus-quantos/?lang=en&view=research#surfaces) · [Data Center](https://fu93.github.io/nexus-quantos/?lang=en&view=data#surfaces)

| Task | Open first | Follow the implementation |
|---|---|---|
| Check data coverage | [Data Center](https://fu93.github.io/nexus-quantos/?lang=en&view=data#surfaces) | [Market UI](../frontend/market.html) · [Daily reports](../core/taiwan_board.py) |
| Inspect strategy health | [Rolling metrics](https://fu93.github.io/nexus-quantos/?lang=en&view=research#surfaces) | [Research tabs](../frontend/app/src/pages/ResearchHub.tsx) · [Strategy Health](../frontend/app/src/pages/StratHealth.tsx) |
| Inspect a stock | [Terminal](../README.md#four-panel-terminal) · [Market guide](MARKET_WORKSPACE.md) | [Terminal UI](../frontend/terminal.html) · [Market data](../core/data_provider.py) |
| Export a chart | [2K examples](https://fu93.github.io/nexus-quantos/?lang=en#charts) · [Chart logic](ARCHITECTURE.md#5-technical-analysis-charts) · [Load history](OPERATIONS.md#load-chart-history) | [Chart Studio](../frontend/app/src/pages/ChartStudio.tsx) → [API](../api/routers/charts.py) → [Renderer](../core/chart_engine.py) |
| Review a signal | [Risk decision](https://fu93.github.io/nexus-quantos/?lang=en#decision) · [Replay checks](REPLAY_CHECKS.md) | [Scanner](../taiwan_strategy/facade.py) → [Decisions](../frontend/app/src/components/DecisionReview.tsx) |
| Compare returns | [Replay data](DEMO_DATA.md) · [Sensitivity tests](BENCHMARK_REPORT.md) | [Ledger](../core/replay_attribution.py) → [Common closes](../api/services/equity_service.py) → [Dashboard](../frontend/app/src/pages/Overview.tsx) |
| Test an order | [Paper ticket](https://fu93.github.io/nexus-quantos/?lang=en#paper) · [Accounting rules](INVARIANTS.md) | [Router](../core/oms/router.py) · [Receipt tests](../tests/test_paper_receipts.py) |
| Audit the separate 11-period study | [Protocol](VALIDATION_PROTOCOL.md) · [Results](VALIDATION_RESULTS.md) | [Replay](../scripts/run_holdout.py) · [Verification](../scripts/verify_holdout.py) |

## Run and maintain

- [Quick start](../README.md#quick-start) · [Demo guide](DEMO_GUIDE.md#english) · [Operations and deployment](OPERATIONS.md) · [Architecture](ARCHITECTURE.md) · [Database schema](db_schema.md)
- [Development and tests](../CONTRIBUTING.md) · [Security](../SECURITY.md) · [Changelog](../CHANGELOG.md)
- [Publish the replay](OPERATIONS.md#publishing-the-static-case) · [Build the offline file](OPERATIONS.md#share-the-interactive-case) · [Observe a first attempt](REPLAY_CHECKS.md#observe-a-first-attempt)

## 繁體中文

[回到首頁](../README.zh-TW.md) · [操作展示](https://fu93.github.io/nexus-quantos/?lang=zh) · [本機安裝](../README.zh-TW.md#在本機執行) · [示範操作](DEMO_GUIDE.md#繁體中文)

[交易終端](https://fu93.github.io/nexus-quantos/?lang=zh&view=terminal#surfaces) · [全台股行情](https://fu93.github.io/nexus-quantos/?lang=zh&view=market#surfaces) · [控制中心](https://fu93.github.io/nexus-quantos/?lang=zh&view=center#surfaces) · [技術分析](https://fu93.github.io/nexus-quantos/?lang=zh&view=studio#surfaces) · [績效與研究](https://fu93.github.io/nexus-quantos/?lang=zh&view=research#surfaces) · [資料中心](https://fu93.github.io/nexus-quantos/?lang=zh&view=data#surfaces)

| 工作 | 先看這裡 | 對應程式 |
|---|---|---|
| 核對資料涵蓋率 | [資料中心](https://fu93.github.io/nexus-quantos/?lang=zh&view=data#surfaces) | [行情介面](../frontend/market.html) · [市場日報](../core/taiwan_board.py) |
| 追蹤策略健康度 | [滾動績效](https://fu93.github.io/nexus-quantos/?lang=zh&view=research#surfaces) | [研究頁面](../frontend/app/src/pages/ResearchHub.tsx) · [策略健康度](../frontend/app/src/pages/StratHealth.tsx) |
| 看盤、查財報與分點 | [四分割終端](../README.zh-TW.md#台股四分割終端) · [行情工作區](MARKET_WORKSPACE.zh-TW.md) | [終端](../frontend/terminal.html) · [資料服務](../core/data_provider.py) |
| 匯出 2K 圖 | [原圖與互動圖](https://fu93.github.io/nexus-quantos/?lang=zh#charts) · [技術分析流程](ARCHITECTURE.md#5-technical-analysis-charts) | [圖表工作室](../frontend/app/src/pages/ChartStudio.tsx) → [API](../api/routers/charts.py) → [繪圖引擎](../core/chart_engine.py) |
| 檢查長榮買訊 | [決策回放](https://fu93.github.io/nexus-quantos/?lang=zh#decision) · [資料核對](REPLAY_CHECKS.md#繁體中文) | [策略掃描](../taiwan_strategy/facade.py) · [決策紀錄](../frontend/app/src/components/DecisionReview.tsx) |
| 比較報酬與曝險 | [範例資料](DEMO_DATA.md) · [敏感度分析](BENCHMARK_REPORT.md) | [對帳](../core/replay_attribution.py) → [收盤日對齊](../api/services/equity_service.py) → [控制中心](../frontend/app/src/pages/Overview.tsx) |
| 模擬下單與重送 | [模擬委託](https://fu93.github.io/nexus-quantos/?lang=zh#paper) · [交易規則](INVARIANTS.md) | [訂單路由](../core/oms/router.py) · [重送測試](../tests/test_paper_receipts.py) |
| 複驗獨立的 11 期研究 | [研究方法](VALIDATION_PROTOCOL.md) · [結果](VALIDATION_RESULTS.md) | [逐期回測](../scripts/run_holdout.py) · [驗算](../scripts/verify_holdout.py) |

## Repository layout · 目錄分工

[操作與發布](OPERATIONS.md) · [系統架構](ARCHITECTURE.md) · [開發與測試](../CONTRIBUTING.md) · [更新紀錄](../CHANGELOG.md)

| Path | Responsibility | 用途 |
|---|---|---|
| [frontend/](../frontend/) · [api/](../api/) | Workspaces and HTTP services | 終端、控制中心與 API |
| [core/](../core/) · [taiwan_strategy/](../taiwan_strategy/) | Pricing, accounting and strategy logic | 行情、帳務與策略 |
| [pipelines/](../pipelines/) · [config/](../config/) | Scheduled data jobs and configuration | 資料更新與排程設定 |
| [examples/](../examples/) · [research/](../research/) | Bundled inputs, notebook and validation | 範例資料與研究驗證 |
| [scripts/](../scripts/) · [tests/](../tests/) | Reproducible runs and automated checks | 重跑與自動測試 |
| [showcase/](showcase/) · [assets/](assets/) | Product screenshots, replay details and benchmark figures | 工作台截圖、對帳畫面與研究圖表 |
| [site/](site/) | Public demo, chart exports and downloadable tables | 展示頁、圖表原檔與資料表 |
