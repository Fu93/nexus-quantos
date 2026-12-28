<h1 align="center"><img src="docs/showcase/nexus.svg" alt="Nexus QuantOS" width="100%"></h1>

<p align="center"><strong>Explore Taiwan’s stock market, test strategies, optimize portfolios and track paper orders.</strong></p>

<p align="center"><a href="README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="https://fu93.github.io/nexus-quantos/?lang=en#live-chart">Explore TSMC</a> &nbsp;·&nbsp; <a href="#quick-start">Quick start</a> &nbsp;·&nbsp; <a href="docs/BENCHMARK_REPORT.md">Benchmarks</a></p>

![Command Center showing the strategy against TAIEX, recent trades and risk limits](docs/showcase/command-en.png)

**Start with one stock.** Open the [interactive TSMC chart](https://fu93.github.io/nexus-quantos/?lang=en#live-chart) and move the cursor across a session to inspect the close and volume. To run the research code in a browser, open the [Colab notebook](https://colab.research.google.com/github/Fu93/nexus-quantos/blob/main/examples/nexus_quantos_tour.ipynb).

## Follow a trade

| Question | Workspace |
| --- | --- |
| Did volume rise with the price? | [Chart Studio](docs/assets/chart_studio_preview.png) puts daily candles, moving averages and volume on the same timeline. |
| How did the strategy perform relative to TAIEX? | [Command Center](docs/showcase/command-en.png) compares the strategy with TAIEX and lists individual trades. |
| What should I check before a paper order? | [Four-panel terminal](docs/assets/terminal_4tile_preview.png) keeps price, flows, financials and position sizing together. |

<a name="four-panel-terminal"></a>

### Nexus Trading Terminal

![TSMC daily chart, market flows, company financials and position sizing in the four-panel terminal](docs/assets/terminal_4tile_preview.png)

### Taiwan market · Feature preview

[Preview #15](https://github.com/Fu93/nexus-quantos/pull/15) adds a market board for TWSE, TPEx and emerging stocks. Rank securities by turnover, inspect filings and browse branch activity by date. This preview shows the December 24, 2026 close. The instructions below install the current main branch.

**Preview screens** · [Command Center](docs/showcase/replay-en.png) · [Desktop terminal](docs/showcase/terminal-en.png) · [Mobile terminal](docs/showcase/phone-en.png)

![Taiwan market with turnover rankings, 20-session trends and Delta Electronics daily prices](docs/showcase/market-en.png)

## Quick start

Use Python 3.12 or 3.13. The dashboard also needs Node.js 22.12+ and npm. Start in a fresh clone because the demo writes to a local database using the [bundled historical data](examples/demo_snapshot/).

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

Once the server starts, open [Command Center](http://127.0.0.1:8501/?lang=en), the [terminal](http://127.0.0.1:8501/terminal?symbol=2330) or [Chart Studio](http://127.0.0.1:8501/charts?lang=en). Stop the server with Ctrl+C.

## Trading costs and performance attribution

In the [six-security historical benchmark](docs/BENCHMARK_REPORT.md), 84 closed trades earned NT$414,747.54 before costs. Fees, taxes and slippage totaled NT$335,218.85. Realized net profit was **NT$79,528.69**. The report lists the sample, fill rules and cost assumptions for this run.

<details>
<summary>Reproduce the research workflow and run focused checks</summary>

After installing the Python dependencies, run these commands independently. The first walks through the backtest, allocation and order checks on historical data. Run the last command in a fresh checkout before seeding demo prices, which can affect the entry-price test.

```bash
python examples/quickstart_flagship_tour.py
quantos friction --market LSE --side BUY --price 25 --shares 4000
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos oms-audit
python -m pytest tests/test_quant_oms_invariants.py -q
```

</details>

## Engineering guides

- **Research** · [Backtests and portfolios](docs/BENCHMARK_REPORT.md) · [Financial and risk invariants](docs/INVARIANTS.md)
- **System design** · [Architecture](docs/ARCHITECTURE.md) · [Database](docs/db_schema.md) · [Order management](core/oms/)
- **Deployment** · [Operations](docs/OPERATIONS.md) · [Docker Compose](docker-compose.yml) · [Local API](http://127.0.0.1:8501/docs)

Use historical data and paper orders to research markets and evaluate strategies. Trading involves risk of loss.

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml) · [MIT](LICENSE) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Cite this project](CITATION.cff) · [Changelog](CHANGELOG.md)
