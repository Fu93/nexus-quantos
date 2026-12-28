# QuantOS demo guide · 示範操作指南

[English](#english) · [繁體中文](#繁體中文) · [Operations](OPERATIONS.md)

## English

Start with the [local setup](../README.md#quick-start). Open the dashboard and follow **Review risk checks → Check prices → Open paper ticket**. The paper account starts with NT$10 million. Ctrl+C ends the demo and clears the session’s paper orders.

In Terminal, choose Soft or Classic. The browser remembers the palette. Use **•••** for more panels. In Command Center, Ctrl+K (⌘K on Mac) searches stocks and workspaces. In Market, press / to search, then Enter to open a stock and inspect its branch calendar.

### Local workspace links

| Task | Open |
|---|---|
| Build a watchlist | [Taiwan market](http://127.0.0.1:8501/market?lang=en) · Compare sectors, trading value and valuations. Star symbols or export a CSV. |
| Check a company | [TSMC 2330](http://127.0.0.1:8501/market?symbol=2330&lang=en) · Switch between daily prices and financials. Inspect monthly sales, all three statements and filing sources. |
| Compare strategies | [Command Center](http://127.0.0.1:8501/?lang=en) · Scan signals, compare risk parity with equal weights and inspect backtests and the paper ledger. |
| Export a chart | [2K Chart Studio](http://127.0.0.1:8501/charts?symbol=2330&lang=en) · Compare daily indicators or export PNG and HTML. |
| Review a trade | [Terminal](http://127.0.0.1:8501/terminal?lang=en) · Inspect charts, size a position, review risk controls and enter a paper order. |
| Check data coverage | [Data Center](http://127.0.0.1:8501/market?lang=en#data) · Inspect feed latency, missing dates, issuer counts by quarter and download progress. |

### Replay a limit order

[![QuantOS decision for Evergreen showing the risk check, 330 candidates and the full ledger](assets/case_en.png)](https://fu93.github.io/nexus-quantos/?lang=en#decision)

[Try a paper order](https://fu93.github.io/nexus-quantos/?lang=en#paper) at the December 21 close. The simulator checks the daily price band before matching at NT$262.

| Buy one lot of 1,000 shares | Result in the historical simulator |
|---|---|
| Limit NT$260 | Within the NT$226.50–276.50 band. The limit is below the closing price, so the order stays unfilled. |
| Limit NT$270 | Fills at NT$262. Selling at the same price costs NT$1,234.02 round trip. |
| Limit NT$300 | Outside the daily band. Cash and shares stay unchanged. |

### Offline report

**Offline demo** · Run `python -I -S scripts/build_offline_case.py`. Open `reports/QuantOS-demo.html` in a browser. This one file includes both languages, eleven downloadable CSVs, four original PNG charts, four interactive charts and the portfolio risk report. No dependencies are needed. [Local viewing options](OPERATIONS.md#share-the-interactive-case)

### Reproduce the results

Run these commands from the repository root. The tour exports charts and the portfolio command generates an HTML risk report.

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

Run `python -I -S scripts/verify_holdout.py` to reconcile both versions of the 11-period study. The [operations guide](OPERATIONS.md) covers portfolio risk, sizing, paper accounts and deployment.

### Developer checks

```bash
python -m pip install -e ".[web,dev]"
python -m pytest tests/test_quant_oms_invariants.py tests/test_demo_workspace.py tests/test_paper_ticket.py tests/test_published_case.py tests/test_portfolio_report.py -q -m "not live_data"
npm --prefix frontend/app test
```

See the [CI workflow](../.github/workflows/ci.yml) for the offline suite, browser build, container checks and static audits. Tests marked `live_data` require separate market databases.

## 繁體中文

依[本機安裝](../README.zh-TW.md#在本機執行)啟動後，從控制中心依序開啟「檢視風控紀錄 → 核對價格 → 開啟模擬委託」。模擬帳戶本金 1,000 萬元。按 Ctrl+C 關閉示範後，本次模擬委託會清除。

交易終端可切換柔和與經典配色，瀏覽器會記住設定。按「•••」展開面板。控制中心按 Ctrl+K（Mac 用 ⌘K）搜尋股票或工作區。行情頁按 / 搜尋，按 Enter 開啟個股與分點日曆。

### 本機工作區入口

| 想做什麼 | 從這裡開始 |
|---|---|
| 找出今天值得追蹤的股票 | [全台股行情](http://127.0.0.1:8501/market?lang=zh-TW)　比較產業漲跌、成交額和估值，收藏自選股或匯出 CSV。 |
| 核對個股與申報資料 | [台積電 2330](http://127.0.0.1:8501/market?symbol=2330&lang=zh-TW)　切換日線和財報，追到月營收、三大報表與原始出處。 |
| 比較策略與資金配置 | [控制中心](http://127.0.0.1:8501/?lang=zh-TW)　掃描訊號，比較風險平價與等權配置，檢視回測和模擬帳本。 |
| 匯出技術分析圖 | [2K 圖表](http://127.0.0.1:8501/charts?symbol=2330&lang=zh-TW)　比較日線指標，匯出 PNG 與互動 HTML。 |
| 檢查一筆交易 | [台股終端](http://127.0.0.1:8501/terminal?lang=zh-TW)　查圖表、試算部位、檢查風控與模擬委託。 |
| 查行情狀態或補資料 | [資料中心](http://127.0.0.1:8501/market?lang=zh-TW#data)　查看來源延遲、缺少日期、各季申報家數與同步進度。 |

### 限價單回放

[![長榮歷史決策卡，包含當日風控依據、330 筆候選訊號與全期對帳](assets/case_zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh#decision)

[試下模擬單](https://fu93.github.io/nexus-quantos/?lang=zh#paper)。12 月 21 日的模擬帳戶先核對漲跌停範圍，再按收盤價 262 元撮合。

| 限價買進一張（1,000 股） | 模擬券商的處理結果 |
|---|---|
| 260 元 | 限價在 226.50 至 276.50 元的漲跌停範圍內，低於收盤價，委託未成交。 |
| 270 元 | 按 262 元成交。若以相同價格賣出，來回手續費與證交稅共 1,234.02 元。 |
| 300 元 | 高於漲停價，券商拒單，現金和持股都不變。 |

### 離線報告

如需**離線展示**，請在專案根目錄執行 `python -I -S scripts/build_offline_case.py`，再用瀏覽器開啟 `reports/QuantOS-demo.html`。檔案包含中英文展示、十一份可下載的 CSV、四張 PNG 原圖、四份互動圖與持倉風險報告。只需要 Python 標準函式庫。[本機開啟方式](OPERATIONS.md#share-the-interactive-case)

### 重現研究結果

在已啟用 Python 虛擬環境的專案根目錄執行以下指令。命令列導覽和投組範例不需要建置網頁前端。

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

執行 `python -I -S scripts/verify_holdout.py` 可核對 11 期研究的兩版帳本。[操作指南](OPERATIONS.md)涵蓋投組風險、部位試算、模擬帳戶與部署。

### 開發者驗證

```bash
python -m pip install -e ".[web,dev]"
python -m pytest tests/test_quant_oms_invariants.py tests/test_demo_workspace.py tests/test_paper_ticket.py tests/test_published_case.py tests/test_portfolio_report.py -q -m "not live_data"
npm --prefix frontend/app test
```

完整離線測試、前端建置、容器與靜態稽核可參考 [CI 設定](../.github/workflows/ci.yml)。標記 `live_data` 的測試需要額外市場資料庫。
