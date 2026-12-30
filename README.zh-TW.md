<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>台股研究與模擬交易平台，整合行情、技術分析、策略回測、投組配置與風控。</strong></p>

<p align="center"><a href="README.md">English</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=zh#surfaces">工作台導覽</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=zh#replay">互動回放</a> &nbsp;·&nbsp; <a href="#chart-studio">2K 技術圖</a> &nbsp;·&nbsp; <a href="#在本機執行">本機安裝</a> &nbsp;·&nbsp; <a href="docs/README.md#繁體中文">專案地圖</a></p>

<a name="台股四分割終端"></a>

## Nexus Trading Terminal · 台股四分割終端

[![台股終端同時顯示台積電走勢、籌碼、財報與投資組合權重](docs/showcase/terminal-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=terminal#surfaces)

輸入 `2330 FA`，四個面板同步顯示台積電走勢、籌碼、財報與投組權重。

[柔和模式](https://fu93.github.io/nexus-quantos/?lang=zh&view=soft#surfaces) · [手機終端](https://fu93.github.io/nexus-quantos/?lang=zh&view=phone#surfaces) · [模擬委託](https://fu93.github.io/nexus-quantos/?lang=zh&view=ticket#surfaces)

## 全台股行情

2026 年 12 月 24 日收盤快照涵蓋上市、上櫃與興櫃 **2,800 檔證券**。從產業成交額排名查看個股日線、分點買賣與公司申報資料。 [250 日核對結果](docs/MARKET_WORKSPACE.zh-TW.md#2026-年-12-月-24-日全市場核對)

| [全市場總覽](https://fu93.github.io/nexus-quantos/?lang=zh&view=market#surfaces) | [資料中心 · 日線與財報涵蓋率](https://fu93.github.io/nexus-quantos/?lang=zh&view=data#surfaces) |
|---|---|
| [![全台股行情的成交額排名、近二十日走勢與台達電日線](docs/showcase/market-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=market#surfaces) | [![各市場日線、分點與財報申報家數](docs/showcase/data-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=data#surfaces) |

<a name="control-center"></a>

## Command Center · 控制中心

[![控制中心並列策略與加權指數報酬、每日持股比重、曝險上限及收盤部位](docs/showcase/command-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=center#surfaces)

以 30、60 或 120 個共同收盤日對照策略與加權指數。逐日查看實際持股比重與風控允許的曝險上限。

[比較報酬](https://fu93.github.io/nexus-quantos/?lang=zh#benchmarks) · [歷史決策](https://fu93.github.io/nexus-quantos/?lang=zh&view=decisions#surfaces) · [回放模擬委託](https://fu93.github.io/nexus-quantos/?lang=zh#paper)

<a name="chart-studio"></a>

## 技術分析 · 2K Chart Studio

[![圖表工作室匯出的台積電日 K、成交量分布、法人動向與 MACD](docs/site/2330.zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&symbol=2330#charts)

輸入 `2330 2K` 匯出 120 日技術圖。互動版可查看均線、MACD、RSI，重設 AVWAP 起算日，切換週線或匯出 3840 × 2160 圖片。

[長榮 2603](https://fu93.github.io/nexus-quantos/?lang=zh&symbol=2603#charts) 的蝴蝶形態在 10 月 16 日出現最後一個轉折點，經過五個交易日，於 10 月 27 日確認。

[圖表工作室畫面](https://fu93.github.io/nexus-quantos/?lang=zh&view=studio#surfaces) · [2330 PNG](docs/site/2330.zh.png) · [2603 PNG](docs/site/2603.zh.png) · [計算流程](docs/ARCHITECTURE.md#5-technical-analysis-charts)

<a name="research-data"></a>

## 策略研究與風控

| [策略健康度](https://fu93.github.io/nexus-quantos/?lang=zh&view=research#surfaces) | [長榮 · 訊號回放](https://fu93.github.io/nexus-quantos/?lang=zh#decision) |
|---|---|
| [![滾動勝率、交易夏普值與收盤淨值](docs/showcase/research-zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh&view=research#surfaces) | [![長榮歷史決策卡，包含當日風控依據、333 筆候選訊號與全期對帳](docs/assets/case_zh.png)](https://fu93.github.io/nexus-quantos/?lang=zh#decision) |

2026 年 12 月 14 日長榮出現買訊，為何沒有進場？最近 20 筆中期出場勝率 35%，剛好達標，交易夏普值 −3.35 仍低於門檻。[回到決策當天](https://fu93.github.io/nexus-quantos/?lang=zh#decision)查看當時可用的資料。

<a name="results"></a>

### 實驗與帳戶

| 情境 | 起始本金 | 範圍 |
|---|---:|---|
| [歷史回放](https://fu93.github.io/nexus-quantos/?lang=zh#replay) | 100 萬元 | 12 檔、74 次掃描、219 個交易日 |
| [均線樣本外研究](https://fu93.github.io/nexus-quantos/?lang=zh#study) | 每期 1,000 萬元 | 2015 年至 2025 年 11 月，每年重選 100 檔，共 379 檔、2,660 個交易日 |
| [成交壓力測試](docs/BENCHMARK_REPORT.md) | 1,000 萬元 | 5 檔股票、兩種開盤成交假設 |
| [模擬帳戶](https://fu93.github.io/nexus-quantos/?lang=zh#paper) | 1,000 萬元 | 限價委託按固定收盤價撮合 |

<details>
<summary>回放報酬、持股曝險與 11 期驗證</summary>

**12 檔回放 · 證交所全日成交股數** · 2026 年 1 月 23 日至 12 月 21 日，333 筆候選訊號中有 79 筆開倉。扣除交易費用 32,866.88 元，淨利 8,346.70 元，未計股利。

| 比較區間 | 策略報酬 | 加權指數報酬 | 策略最大回撤 |
|---|---:|---:|---:|
| 120 個共同收盤日 · 2026-06-29 至 2026-12-21 | −1.63% | −12.18% | −4.20% |

平均持股比重 5.30%，其中 88 天收盤時全數持有現金。策略領先大盤 10.55 個百分點，落後同曝險基準（−0.46%）1.16 個百分點。[基準算法](docs/REPLAY_CHECKS.md#繁體中文)

[333 筆決策](docs/site/case-decisions.csv) · [131 筆出場](docs/site/case-exits.csv) · [219 天帳本](docs/site/case-daily.csv) · [12 組個股排除試驗](docs/site/case-universe.csv)

**開盤委託實驗** · 2015 年至 2025 年 11 月，固定均線策略 11 期全數虧損。每期以 1,000 萬元起算，收盤後依動能排序，按歷史成交量決定次日開盤的委託張數。25,154 筆候選中有 2,593 筆進場，各年代號最小的十檔股票占 7.83%。分割調整版的占比為 75.38%。

| 每期平均淨報酬 | 報酬率 |
|---|---:|
| **固定均線 · 納入公司行動與成交量限制** | **−11.47%** |
| 滾動訓練 · 每期用前 120 個交易日選參數 | −6.21% |
| 依前日收盤曝險調整的加權指數 | +1.40% |
| 加權指數 | +11.78% |

策略計入稅前股利與期末持股市值，基準採價格指數。

**[收盤五檔](docs/VALIDATION_RESULTS.md#how-deep-are-the-displayed-books)** · 將有效股票的買盤和賣盤分開計算，2026 年 12 月 29 日有 55.27% 的單邊五檔合計不足 50 張，12 月 30 日升至 57.06%。

[比較 24 組實驗](https://fu93.github.io/nexus-quantos/?lang=zh#study) · [研究方法與結果](docs/VALIDATION_RESULTS.md) · [2,970 筆公司行動](docs/site/auction/action_terms.csv) · [委託決策](docs/site/auction/orders.csv) · [逐日帳本](docs/site/auction/daily.csv)

</details>

[個股排除試驗](https://fu93.github.io/nexus-quantos/?lang=zh#universe-audit) · [成交假設](docs/DEMO_DATA.md#replay-inputs-and-execution-assumptions) · [停損與風控複核](docs/EXECUTION_REVIEW.md#繁體中文) · [回放截圖](docs/showcase/replay-zh.png)

## 系統架構

| 模組 | 處理流程 |
|---|---|
| [行情資料](core/data_provider.py) | 對齊交易日、價量與股數單位。[財報服務](core/pit_engine.py)依訊號日期選取當時已公開的報表。 |
| [策略研究](taiwan_strategy/) | 執行選股、風控與次日成交模擬，再由[帳本](core/replay_attribution.py)核對現金、部位、費用與出場明細。 |
| [操作介面](frontend/app/) | FastAPI 提供 React 與 TypeScript 控制中心及[交易終端](frontend/terminal.html)所需資料。[匯出工具](scripts/export_demo_case.py)把同一份回放轉成離線展示與 CSV 帳本。 |

[架構設計](docs/ARCHITECTURE.md) · [投組最佳化](core/hrp_optimizer.py) · [委託管理](core/oms/) · [交易規則](docs/INVARIANTS.md)

## 在本機執行

使用 Python 3.12 或 3.13、Node.js 22.12 以上版本及 npm。安裝後即可離線回放 12 檔樣本。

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

開啟[控制中心](http://127.0.0.1:8501/?lang=zh-TW)或[交易終端](http://127.0.0.1:8501/terminal?lang=zh-TW)。關閉示範後會清除模擬委託。使用 `quantos serve` 可[建立全市場工作區](docs/MARKET_WORKSPACE.zh-TW.md)。

## 文件與原始碼

[專案地圖](docs/README.md#繁體中文) · [離線展示與驗證](docs/DEMO_GUIDE.md#繁體中文) · [部署](docs/OPERATIONS.md) · [研究筆記本](examples/nexus_quantos_tour.ipynb)

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [貢獻指南](CONTRIBUTING.md) · [安全回報](SECURITY.md) · [引用](CITATION.cff) · [更新紀錄](CHANGELOG.md)
