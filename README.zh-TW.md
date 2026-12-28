<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>在同一個工作站追蹤台股行情、回測策略、最佳化投資組合與模擬下單。</strong></p>

<p align="center"><a href="README.md">English</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=zh#surfaces">工作台導覽</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=zh#decision">互動回放</a> &nbsp;·&nbsp; <a href="#chart-studio">2K 技術圖</a> &nbsp;·&nbsp; <a href="#在本機執行">本機安裝</a> &nbsp;·&nbsp; <a href="docs/README.md#繁體中文">專案地圖</a></p>

<a name="台股四分割終端"></a>

## Nexus Trading Terminal · 台股四分割終端

[![台股終端同時顯示台積電走勢、籌碼、財報與投資組合權重](docs/showcase/terminal-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=terminal#surfaces)

輸入 `2330 FA`，同時查看台積電走勢、籌碼、財報與投組權重。右上角可切換預設的「**柔和**」與圖中的「**經典**」。切換時保留股票、指標與面板，瀏覽器會記住配色。按「**•••**」可展開其他功能。

[柔和模式](https://fu93.github.io/nexus-quantos/?lang=zh&view=soft#surfaces) · [手機終端](https://fu93.github.io/nexus-quantos/?lang=zh&view=phone#surfaces) · [模擬委託](https://fu93.github.io/nexus-quantos/?lang=zh&view=ticket#surfaces)

<details>
<summary>全台股行情 · 2,800 檔證券與分點日曆</summary>

[![全台股行情的成交額排名、近二十日走勢與台達電日線](docs/showcase/market-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=market#surfaces)

圖為 2026 年 12 月 24 日的收盤快照，涵蓋 2,800 檔上市、上櫃與興櫃證券。按 `/` 搜尋代號，按 Enter 開啟個股，再選「分點日曆」查當天的買賣張數。

</details>

<a name="control-center"></a>

## Command Center · 控制中心

[![控制中心並列策略與加權指數報酬、每日持股比重、曝險上限及收盤部位](docs/showcase/command-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=center#surfaces)

在示範工作區選擇 **30D、60D 或 120D**，用相同的收盤日比較策略與大盤。移動游標可同時查看當天的累積報酬與持股比重。右欄分開列出風控允許的曝險上限與回測實際部位。按 **Ctrl+K**（Mac 用 **⌘K**）即可查股票或切換工作區。

[切換報酬區間](https://fu93.github.io/nexus-quantos/?lang=zh#benchmarks) · [查看決策紀錄](https://fu93.github.io/nexus-quantos/?lang=zh&view=decisions#surfaces) · [核對帳本](docs/REPLAY_CHECKS.md#繁體中文)

<a name="chart-studio"></a>

## 技術分析 · 2K Chart Studio

[![圖表工作室匯出的台積電日 K、成交量分布、法人動向與 MACD](docs/site/2330.zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&symbol=2330#charts)

在交易終端輸入 `2330 2K`，或從控制中心開啟「**2K 圖表**」。兩個入口使用相同的日線資料。範例涵蓋截至 2026 年 12 月 21 日的 120 個交易日。

| 輸出 | 可以查看的內容 |
|---|---|
| **2K PNG** | 價格、成交量與動能三個面板。按共同收盤日比較大盤，在有連續報表的期間查看外資與投信累計買賣超。 |
| **互動 HTML** | 逐日檢視 MA20、MA60、MA120、MACD 與 RSI。可切換週線、重設 AVWAP 起算日，或將當前畫面匯出為 3840 × 2160 圖片。 |

以[長榮 2603 的 2K 圖](https://fu93.github.io/nexus-quantos/?lang=zh&symbol=2603#charts)為例，蝴蝶形態的最後一個轉折點落在 10 月 16 日。再觀察五個交易日，到 10 月 27 日才能確認。這項標記用於回顧走勢，不會觸發下單。

[圖表工作室畫面](https://fu93.github.io/nexus-quantos/?lang=zh&view=studio#surfaces) · [2330 PNG](docs/site/2330.zh.png) · [2603 PNG](docs/site/2603.zh.png) · [計算流程](docs/ARCHITECTURE.md#5-technical-analysis-charts)

<a name="research-data"></a>

## 策略研究與資料涵蓋率

| [績效與研究 · 策略健康度](https://fu93.github.io/nexus-quantos/?lang=zh&view=research#surfaces) | [資料中心 · 全市場涵蓋率](https://fu93.github.io/nexus-quantos/?lang=zh&view=data#surfaces) |
|---|---|
| [![滾動勝率、交易夏普值與收盤淨值](docs/showcase/research-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=research#surfaces) | [![各市場日線、分點與財報申報家數](docs/showcase/data-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=data#surfaces) |
| 追蹤 12 檔歷史回放的滾動勝率、交易夏普值與收盤淨值。 | 從 2026 年 12 月 24 日全市場快照，分市場核對已收錄的交易日、分點紀錄與財報申報家數。 |
| [比較獨立的 11 期均線研究](https://fu93.github.io/nexus-quantos/?lang=zh#study) | [行情資料指南](docs/MARKET_WORKSPACE.zh-TW.md) |

## 在本機執行

離線示範的資料中心提供 12 檔唯讀樣本。點代號進入終端，也能直接開啟 2K 技術圖。全市場日線和財報可另行[建立行情工作區](docs/MARKET_WORKSPACE.zh-TW.md)。

請先安裝 Python 3.12 或 3.13。完整工作台另需附帶 npm 的 Node.js 22.12 以上版本。首次安裝需要連網，之後可用[內附資料](examples/demo_snapshot/)離線示範。

**macOS / Linux**

```bash
git clone https://github.com/Fu93/nexus-quantos.git
cd nexus-quantos
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[web]"
(cd frontend/app && npm ci && npm run build)
quantos demo
```

<details>
<summary>Windows PowerShell</summary>

```powershell
git clone https://github.com/Fu93/nexus-quantos.git
Set-Location nexus-quantos
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"
npm --prefix frontend/app ci
npm --prefix frontend/app run build
.\.venv\Scripts\quantos.exe demo
```

</details>

建置完整工作台後，開啟[收盤檢視](http://127.0.0.1:8501/?lang=zh)，依序點選 **檢視風控紀錄 → 核對價格 → 開啟模擬委託**。[完整四格終端](http://127.0.0.1:8501/terminal?lang=zh-TW)也能切換繁體中文和英文。公司名、券商分點名和公告保留原文。

`quantos demo` 會建立獨立暫存目錄和本金 1,000 萬元的模擬帳戶。按 Ctrl+C 正常關閉後，這次的模擬委託會清除。[操作指南](docs/OPERATIONS.md)另有 Docker 啟動方式、加速重跑和資料路徑說明。

要使用自己的行情資料，請執行 `quantos serve` 並開啟[資料中心](http://127.0.0.1:8501/market?lang=zh-TW#data)。[設定日線、財報、盤中報價與分點歷史](docs/MARKET_WORKSPACE.zh-TW.md)。

<details>
<summary>啟動本機服務後，直接前往指定功能</summary>

| 想做什麼 | 從這裡開始 |
|---|---|
| 找出今天值得追蹤的股票 | [全台股行情](http://127.0.0.1:8501/market?lang=zh-TW)　比較產業漲跌、成交額和估值，收藏自選股或匯出 CSV。 |
| 核對個股與申報資料 | [台積電 2330](http://127.0.0.1:8501/market?symbol=2330&lang=zh-TW)　切換日線和財報，追到月營收、三大報表與原始出處。 |
| 比較策略與資金配置 | [控制中心](http://127.0.0.1:8501/?lang=zh-TW)　掃描訊號，比較風險平價與等權配置，檢視回測和模擬帳本。 |
| 匯出技術分析圖 | [2K 圖表](http://127.0.0.1:8501/charts?symbol=2330&lang=zh-TW)　比較日線指標，匯出 PNG 與互動 HTML。 |
| 檢查一筆交易 | [台股終端](http://127.0.0.1:8501/terminal?lang=zh-TW)　查圖表、試算部位、檢查風控與模擬委託。 |
| 查行情狀態或補資料 | [資料中心](http://127.0.0.1:8501/market?lang=zh-TW#data)　查看來源延遲、缺少日期、各季申報家數與同步進度。 |

</details>

如需**離線展示**，請在專案根目錄執行 `python -I -S scripts/build_offline_case.py`，再用瀏覽器開啟 `reports/QuantOS-demo.html`。檔案包含中英文展示、十一份可下載的 CSV、四張 PNG 原圖、四份互動圖與持倉風險報告。只需要 Python 標準函式庫。[本機開啟方式](docs/OPERATIONS.md#share-the-interactive-case)

## 長榮交易訊號與風控決策回放

2026 年 12 月 14 日，長榮（`2603`）收在 251.50 元，觸發中期買訊。最近 20 筆中期出場（含分批出場）的勝率為 35%，剛好達標。交易夏普值為 −3.36，風控維持暫停新增多單。[回到決策當天](https://fu93.github.io/nexus-quantos/?lang=zh#decision)，檢視規則後再揭開後續走勢。

[模擬下單](https://fu93.github.io/nexus-quantos/?lang=zh#paper) · [回放截圖](docs/showcase/replay-zh.png) · [三題操作測試](https://fu93.github.io/nexus-quantos/?lang=zh#trial)

<details>
<summary>查看決策紀錄與三種限價的模擬結果</summary>

[![長榮歷史決策卡，包含當日風控依據、330 筆候選訊號與全期對帳](docs/assets/case_zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh#decision)

[試下模擬單](https://fu93.github.io/nexus-quantos/?lang=zh#paper)。12 月 21 日的模擬帳戶先核對漲跌停範圍，再按收盤價 262 元撮合。

| 限價買進一張（1,000 股） | 模擬券商的處理結果 |
|---|---|
| 260 元 | 限價在 226.50 至 276.50 元的漲跌停範圍內，低於收盤價，委託未成交。 |
| 270 元 | 按 262 元成交。若以相同價格賣出，來回手續費與證交稅共 1,234.02 元。 |
| 300 元 | 高於漲停價，券商拒單，現金和持股都不變。 |

</details>

<a name="results"></a>

## 回測結果

[停損規則、風控複核與重算差異](docs/EXECUTION_REVIEW.md#繁體中文)

12 檔樣本共掃描 **74 次，產生 330 筆候選訊號**。風控攔截 149 筆，98 筆已有持倉，4 筆空方訊號缺少當日可借券股數。其餘 79 筆開倉，分批出場共計 131 筆成交。

| 比較區間 | 策略報酬 | 加權指數報酬 | 策略最大回撤 |
|---|---:|---:|---:|
| 120 個共同收盤日 · 2026-06-29 至 2026-12-21 | −1.64% | −12.18% | −4.21% |

這段期間平均持股比重為 **5.30%**，其中 88 天收盤時全數持有現金。以每天收盤持股比重乘上下一交易日的加權指數報酬，再逐日複利，同曝險基準報酬為 **−0.46%**。策略相對全額投資大盤領先 **10.54 個百分點**，相對同曝險基準則落後 **1.17 個百分點**。基準的現金收益與交易成本均設為零。差額仍包含選股、交易時點和成本的影響。

全期從 2026 年 1 月 23 日至 12 月 21 日，共 **219 個交易日**。本金 100 萬元，扣除 32,855.14 元交易成本後，淨利 **7,544.44 元**。每日按收盤價計算持股市值，未計股利。

[330 筆決策](docs/site/case-decisions.csv) · [131 筆出場](docs/site/case-exits.csv) · [219 天帳本](docs/site/case-daily.csv) · [12 組個股排除試驗](docs/site/case-universe.csv)

[核對候選訊號筆數與訂單重送流程](docs/REPLAY_CHECKS.md#繁體中文)

### 11 期樣本外驗證

另一項均線策略研究從 2015 年至 2025 年 11 月，每年重選 100 檔股票，共涵蓋 379 檔、2,660 個交易日。沿用相同的進場與風控規則，對照五次股票分割對結果的影響。

| 每期平均報酬 | 原始價量 | 分割調整後 | 加權指數 |
|---|---:|---:|---:|
| 11 期 · 未計股利 | −15.21% | −15.05% | +11.78% |

[切換策略與比較基準](https://fu93.github.io/nexus-quantos/?lang=zh#study) · [研究方法與結果](docs/VALIDATION_RESULTS.md) · [逐日帳本](docs/site/split/holdout_daily.csv)

<details>
<summary>交易成本、成交假設與敏感度分析</summary>

- **個股集中度**　台積電貢獻 13,778.02 元。從原帳本扣除這些交易後，損益為 −6,233.58 元。[用其餘 11 檔重新選股](docs/DEMO_DATA.md#what-if-one-symbol-is-left-out)後，候選清單與部位隨之改變，損益為 −4,956.61 元。
- **價量與成交條件**　原始資料的淨利為 7,152.54 元，統一 0052 分割基準後為 8,100.08 元。再加入延長的行情與財報後為 7,544.44 元。原始期間改用交易所成交量後為 8,909.42 元。若將本頁回測的有利跳空改按開盤價停利，淨利為 20,746.53 元。[比較各組輸入](docs/DEMO_DATA.md)。
- **開盤優先權**　獨立的[五檔均線壓力測試](docs/BENCHMARK_REPORT.md)採當日有效委託時損益為 −198,352.33 元，假設漲停開盤能優先成交時為 −143,549.73 元。
- **撮合方式**　研究回測在次日開盤進場，同日觸及停損與停利時先計停損。[模擬委託](docs/assets/replay_ticket_zh.png)按單一收盤價撮合。

</details>

## 重現與驗證

<details>
<summary>從命令列重現回放、投資組合與研究報告</summary>

在已啟用 Python 虛擬環境的專案根目錄執行以下指令。命令列導覽和投組範例不需要建置網頁前端。

```bash
python scripts/export_demo_case.py --check
quantos tour --output-dir reports
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos risk 2330:0.3,2603:0.3 --source demo --html reports/portfolio.html
quantos crossover 2603 --source demo
```

執行 `python -I -S scripts/verify_holdout.py` 可核對 11 期研究的兩版帳本。[操作指南](docs/OPERATIONS.md)涵蓋投組風險、部位試算、模擬帳戶與部署。

</details>

<details>
<summary>開發者可執行的重點驗收</summary>

```bash
python -m pip install -e ".[web,dev]"
python -m pytest tests/test_quant_oms_invariants.py tests/test_demo_workspace.py tests/test_paper_ticket.py tests/test_published_case.py tests/test_portfolio_report.py -q -m "not live_data"
npm --prefix frontend/app test
```

完整離線測試、前端建置、容器與靜態稽核可參考 [CI 設定](.github/workflows/ci.yml)。標記 `live_data` 的測試需要額外市場資料庫。

</details>

<details>
<summary>系統架構與資料流</summary>

| 模組 | 處理流程 |
|---|---|
| [行情資料](core/data_provider.py) | 對齊交易日、價量與股數單位。[財報服務](core/pit_engine.py)依訊號日期選取當時已公開的報表。 |
| [策略研究](taiwan_strategy/) | 執行選股、風控與次日成交模擬，再由[帳本](core/replay_attribution.py)核對現金、部位、費用與出場明細。 |
| [操作介面](frontend/app/) | FastAPI 提供 React 與 TypeScript 控制中心及[交易終端](frontend/terminal.html)所需資料。[匯出工具](scripts/export_demo_case.py)把同一份回放轉成離線展示與 CSV 帳本。 |

</details>

## 原始碼導覽

[專案地圖](docs/README.md#繁體中文) · [基準測試](docs/BENCHMARK_REPORT.md)

| 主題 | 入口 |
|---|---|
| 研究與配置 | [台股策略](taiwan_strategy/) · [報酬對齊](core/portfolio_history.py) · [HRP](core/hrp_optimizer.py) · [互動筆記本](examples/nexus_quantos_tour.ipynb) |
| FastAPI 與 React | [API](api/) · [收盤檢視](frontend/app/) · [圖表匯出](core/chart_engine.py) · [展示資料產生器](scripts/export_demo_case.py) |
| 交易與對帳 | [委託管理](core/oms/) · [交易費率](core/trading_constants.py) · [交易規則](docs/INVARIANTS.md) |
| 參與專案 | [架構](docs/ARCHITECTURE.md) · [貢獻指南](CONTRIBUTING.md) · [安全通報](SECURITY.md) · [引用與文獻](CITATION.cff) |

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [貢獻指南](CONTRIBUTING.md) · [安全回報](SECURITY.md) · [引用](CITATION.cff) · [更新紀錄](CHANGELOG.md)
