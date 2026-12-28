<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>在同一個工作站追蹤台股行情、回測策略、最佳化投資組合與模擬下單。</strong></p>

<p align="center"><a href="README.md">English</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=zh#live-chart">台積電互動圖</a> &nbsp;·&nbsp; <a href="#快速體驗">本機安裝</a> &nbsp;·&nbsp; <a href="docs/BENCHMARK_REPORT.md">回測報告</a></p>

![控制中心的台股加權指數、策略淨值與近期交易](docs/showcase/command-zh.png)

**第一次使用？** 打開[台積電互動日線](https://fu93.github.io/nexus-quantos/?lang=zh#live-chart)，移動游標查看日期、收盤價與成交量。想跟著程式跑一次回測，可開啟 [Colab 筆記本](https://colab.research.google.com/github/Fu93/nexus-quantos/blob/main/examples/nexus_quantos_tour.ipynb)。

## 從一檔股票到一筆交易

| 想查什麼 | 在哪裡看 |
| --- | --- |
| 台積電這段走勢，成交量有跟上嗎？ | [圖表工作坊](docs/assets/chart_studio_preview.png)　對照日線、均線與成交量。 |
| 策略與大盤的表現如何？ | [控制中心](docs/showcase/command-zh.png)　比較策略淨值與加權指數，再查看個別交易。 |
| 送出模擬委託前要檢查什麼？ | [四分割終端](docs/assets/terminal_4tile_preview.png)　同時核對價格、籌碼、財務和部位。 |

<a name="台股四分割終端"></a>

### Nexus Trading Terminal · 台股四分割終端

![台股終端同時顯示台積電日線、籌碼、公司財務與部位試算](docs/assets/terminal_4tile_preview.png)

### 全台股行情 · 功能預覽

[預覽版 #15](https://github.com/Fu93/nexus-quantos/pull/15) 加入上市、上櫃與興櫃行情，可按成交額排序，查看個股財報與分點日曆。下圖是 2026 年 12 月 24 日的歷史收盤快照。下方安裝步驟使用目前的主分支。

**預覽畫面**　[新版控制中心](docs/showcase/replay-zh.png) · [桌機終端](docs/showcase/terminal-zh.png) · [手機終端](docs/showcase/phone-zh.png)

![全台股行情的成交額排名、近二十日走勢與台達電日線](docs/showcase/market-zh.png)

## 快速體驗

使用 Python 3.12 或 3.13。控制中心另需 Node.js 22.12 以上及 npm。建議使用全新的專案目錄，示範指令會在本機建立資料庫並載入[隨附的歷史資料](examples/demo_snapshot/)。

```bash
git clone https://github.com/Fu93/nexus-quantos.git
cd nexus-quantos
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[web,dev]"
python scripts/seed_demo_snapshot.py
npm --prefix frontend/app ci
npm --prefix frontend/app run build
quantos serve --host 127.0.0.1 --port 8501
```

<details>
<summary>Windows PowerShell</summary>

```powershell
git clone https://github.com/Fu93/nexus-quantos.git
Set-Location nexus-quantos
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web,dev]"
.\.venv\Scripts\python.exe scripts/seed_demo_snapshot.py
npm --prefix frontend/app ci
npm --prefix frontend/app run build
.\.venv\Scripts\quantos.exe serve --host 127.0.0.1 --port 8501
```

</details>

啟動後開啟 [控制中心](http://127.0.0.1:8501/?lang=zh-TW)、[台股終端](http://127.0.0.1:8501/terminal?symbol=2330) 或 [圖表工作坊](http://127.0.0.1:8501/charts)。按 Ctrl+C 結束。

## 交易成本與績效歸因

在[六檔證券的歷史回測](docs/BENCHMARK_REPORT.md)中，84 筆已平倉交易合計毛利為新台幣 414,747.54 元。手續費、稅與滑價合計 335,218.85 元，已實現淨利為 **79,528.69 元**。報告列出本次回測的樣本、成交規則與成本假設。

<details>
<summary>在本機重跑研究流程與驗證</summary>

安裝 Python 相依套件後，可獨立執行下列指令。第一行以隨附資料跑過回測、資金配置和委託檢查。最後一行測試請在尚未匯入示範資料的乾淨目錄執行，以免已存的價格影響進場價測試。

```bash
python examples/quickstart_flagship_tour.py
quantos friction --market LSE --side BUY --price 25 --shares 4000
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos oms-audit
python -m pytest tests/test_quant_oms_invariants.py -q
```

</details>

## 技術文件

- **研究方法**　[回測與配置報告](docs/BENCHMARK_REPORT.md) · [金融計算與風控規則](docs/INVARIANTS.md)
- **系統設計**　[架構](docs/ARCHITECTURE.md) · [資料庫](docs/db_schema.md) · [訂單管理](core/oms/)
- **部署**　[維運手冊](docs/OPERATIONS.md) · [Docker Compose](docker-compose.yml) · [本機 API](http://127.0.0.1:8501/docs)

適用於量化研究、策略驗證與模擬交易。示範採用歷史資料，實際交易有虧損風險。

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [貢獻指南](CONTRIBUTING.md) · [安全回報](SECURITY.md) · [引用](CITATION.cff) · [更新紀錄](CHANGELOG.md)
