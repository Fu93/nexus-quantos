# Nexus QuantOS

**English** | [繁體中文](README.zh-TW.md)

**A Market-Agnostic, Fail-Closed Quantitative Research, Multi-Asset OMS & Institutional Terminal Platform**  
*(Reference implementation calibrated to TWSE / TPEx / TAIFEX statutory microstructure & crypto perpetuals)*

[![CI](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml/badge.svg)](https://github.com/Fu93/nexus-quantos/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![DuckDB + Polars](https://img.shields.io/badge/Lakehouse-DuckDB%20%2B%20Polars-FFF000?logo=duckdb&logoColor=black)
![React 19 + TS](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TS%205.8-61DAFB?logo=react&logoColor=black)
![Offline Tests](https://img.shields.io/badge/Tests-1%2C155%2B%20Offline%20Passing-brightgreen)
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Fu93/nexus-quantos/blob/main/examples/nexus_quantos_tour.ipynb)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

---

## Visual Tour

### 1. Four-Tile Institutional Terminal (`/terminal`)
Zero-CDN, FDC3-linked multi-panel workspace combining real-time candlestick/AVWAP charts, microstructure & chip penetration, statutory Point-in-Time (TWSE Art. 36) revenue/financial radar, and Black–Litterman SLSQP execution desk:

![Taiwan Bloomberg-Style 4-Tile Terminal](docs/assets/terminal_4tile_preview.png)

### 2. React 19 + TypeScript 5.8 + ECharts 5 Command Center (`/`)
Zero-CDN, runtime Zod-validated 6-hub institutional cockpit (`Overview`, `Signals`, `2K Chart Studio`, `Execution & Cross-Asset Allocation`, `Performance & Research` [4 sub-tabs: Performance, Strategy Health, Walk-Forward, Factors], and `System Ops` [2 sub-tabs: Command Center, System Health]):

![Nexus QuantOS React 19 Command Center](docs/assets/command_center_preview.png)

### 3. Dual-Track 2K Quantitative Chart Studio (`core/chart_engine.py` · `/charts` · `<TICKER> 2K`)
Integrated directly into both the React 19 Command Center (`/charts`, with `EN / 繁中` toggle via `?lang=en`) and Bloomberg Terminal Tile 1 (`2330 2K` `<GO>`), rendering `~2K High-DPI (~2460 x 1460 px)` 3-panel PNGs alongside 100% offline TradingView v5.2 interactive HTML5 dashboards:

![Nexus QuantOS 2K Chart Studio](docs/assets/chart_studio_preview.png)

![0050 2K Quantitative Chart](docs/assets/0050_sample_2k.png)

---

## System Architecture

```mermaid
flowchart LR
    subgraph Sources["Market & Regulatory Feeds"]
        TW["TWSE / TPEx / MOPS\n(Statutory Art. 36 PIT)"]
        TF["TAIFEX Futures & Options"]
        CR["Yahoo Finance / Crypto Feeds"]
    end

    subgraph Storage["Hybrid Storage Layer"]
        DB["SQLite WAL via core/db_helper\n(0 Raw Connections · Busy Retry)"]
        LH["DuckDB + Polars\nHive-Partitioned Parquet Lakehouse"]
    end

    subgraph Core["Quantitative Core & OMS"]
        PIT["core/pit_engine.py\nZero-Lookahead Statutory Gate"]
        OPT["Black-Litterman + Condat KKT Simplex\n& Bailey-Lopez de Prado DSR/PSR"]
        OMS["core/oms/ (10 Modules)\nUnidirectional FSM · Margin · Almgren-Chriss"]
        BT["taiwan_strategy/backtest/\nT+1 Open · SL-First · Tick Mesh · PnL==dEquity"]
        PIPE["pipelines/ (59 Modules)\nTechnical · Harmonics · Arbitrage · WFO"]
    end

    subgraph API["FastAPI Backend (126+ Endpoints)"]
        RTR["Pure-ASGI Two-Tier Auth + Symbol Guard\n8 Domain Routers · 14 API Services"]
    end

    subgraph UI["Presentation Surfaces"]
        TERM["4-Tile Bloomberg Terminal\n(/terminal & /terminal/popout)"]
        SPA["React 19 + Vite 6 + Zod 4 SPA\n(frontend/app/ · 6 Consolidated Hubs)"]
        CHR["Integrated 2K Chart Studio\n(2K PNG + Offline TradingView HTML5)"]
    end

    Sources --> Storage --> Core --> API --> UI
```

Deep-dive engineering documentation:
- [Reproducible Quantitative Benchmark Report](docs/BENCHMARK_REPORT.md) · [Interactive Colab Tour](examples/nexus_quantos_tour.ipynb)
- [System Architecture](docs/ARCHITECTURE.md) · [Quantitative & Engineering Invariants](docs/INVARIANTS.md)
- [Operations & Deployment Guide](docs/OPERATIONS.md) · [Database Schema](docs/db_schema.md)
- [Security Policy](SECURITY.md) · [Contributing Guide](CONTRIBUTING.md) · [Academic Citations](CITATION.cff) · [Changelog](CHANGELOG.md)

---

## Key Financial-Engineering Highlights

| Pillar | Institutional Implementation | Authoritative Modules |
|---|---|---|
| **Multi-Asset OMS & Cryptographic Audit** | Unidirectional order state machine, atomic `OVERFILL_GUARD`, in-flight TWAP/VWAP/Iceberg reservation, naked-sell & odd-lot short/cover lockout, 90% TW short margin lock, TAIFEX `<100%` margin call & `<25%` forced liquidation, SHA-256 hash-chained audit journal (`/api/terminal/oms/audit_journal`), 2,000-step adversarial property fuzzer, and Almgren–Chriss HJB slicing with Hamilton exact conservation. | `core/oms/` (11 modules), `tests/test_oms_property_fuzzing.py` |
| **Pluggable Global MarketSpec & Friction** | Immutable multi-market microstructure registry (`core/market_spec.py`) covering `TWSE` (`0.30%` stock / `0.10%` ETF / `0.15%` day-trade / 2-sided `0.002%` futures), `LSE` (`0.50%` buy SDRT + £1 PTM levy), `US` (RegNMS ticks + SEC Sec. 31 + FINRA TAF), and `BINANCE_PERP`, exposed via `/api/market/specs` & `/api/market/friction_quote`. | `core/market_spec.py`, `core/trading_constants.py`, `core/institutional_friction_engine.py` |
| **Zero-Lookahead Backtest, PIT & Purged-CV ML** | Default `T+1` open fills, tick-snap prior to 20% cap, conservative `sl_first` collision, exact `sum(pnl_net) == Δequity` reconciliation, TWSE Art. 36 statutory PIT (`core/pit_engine.py`), and reproducible `CombinatorialPurgedCV` XGBoost trainer (`tools/train_alpha_model.py`) with sidecar provenance & drift guard. | `taiwan_strategy/backtest/engine.py`, `core/pit_engine.py`, `tools/train_alpha_model.py` |
| **Statistical Rigor, BL & Hierarchical Risk Parity** | Scale-invariant non-normal Probabilistic & Deflated Sharpe Ratio (`Bailey & López de Prado 2014`) + BH FDR; Black–Litterman (`1992`) with exact Condat KKT bounded simplex projection; and **Hierarchical Risk Parity (`HRP`, López de Prado 2016)** wired into `BlackLittermanOptimizer(objective="HRP")` and live `/api/terminal/optimize_portfolio` side-by-side comparison. | `core/deflated_sharpe.py`, `core/portfolio_optimizer.py`, `core/hrp_optimizer.py` |
| **Fail-Closed Security & CI Ratchets** | Pure-ASGI two-tier token auth (zero-friction loopback, `ApiBindRefused` on unauthenticated non-loopback binds, `secrets.compare_digest` over HTTP & WebSocket), app-level symbol identity gate (`404` unknown vs `503` registry down vs `200 DATA_UNAVAILABLE`), zero `pickle.load` / `eval` / `exec`, and 7 enforced CI static ratchets. | `api/auth.py`, `api/services/terminal_symbol_guard.py`, `tools/audit_*.py` |

---

## Quick Start

### 1. Run the 15-Second Offline Flagship Tour (No Server or Database Required)

Executes all 5 institutional pillars end-to-end on bundled real frozen historical TWSE market bars (`2330`, `2454`, `2317`, `2382`, `2603`, `0050`):

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[web,dev]"

# Verify all 5 pillars (T+1 Backtest -> DSR -> Black-Litterman -> Almgren-Chriss OMS -> 2K Chart)
python examples/quickstart_flagship_tour.py

# Unified CLI installed via pyproject.toml [project.scripts]
quantos --help
```

### 2. Launch Full Interactive Terminal & React 19 Command Center (Local Demo)

```bash
# Optional: seed 12 real historical TWSE tickers + TAIEX + real engine-computed demo backtest/IC
python scripts/seed_demo_snapshot.py

# Optional: build the React 19 Command Center SPA
cd frontend/app && npm ci && npm run build && cd ../..

# Start FastAPI + 4-Tile Terminal + React 19 SPA on loopback (zero-friction local mode)
python main.py serve --host 127.0.0.1 --port 8501
```

Open in your browser:
- **4-Tile Bloomberg Terminal**: `http://127.0.0.1:8501/terminal?symbol=2330`
- **React 19 Command Center**: `http://127.0.0.1:8501/`
- **Interactive OpenAPI Docs**: `http://127.0.0.1:8501/docs`

*(Run `python scripts/seed_demo_snapshot.py --clean` at any time to restore an unseeded, strictly fail-closed checkout.)*

### 3. One-Command Docker Compose Deployment

```bash
# Set a strong API token first (fail-closed: compose refuses startup without QUANTOS_API_TOKEN)
# macOS / Linux:
export QUANTOS_API_TOKEN="your-secret-token"
# Windows PowerShell:
# $env:QUANTOS_API_TOKEN = "your-secret-token"

# Clean fail-closed production server
docker compose up --build quantos-web

# OR one-command pre-seeded Demo Snapshot server (12 real TWSE stocks + TAIEX)
docker compose --profile demo up --build quantos-demo
```

`docker-compose.yml` publishes `127.0.0.1:8501:8501` and requires `QUANTOS_API_TOKEN`. Passing `?token=...` once persists it in `localStorage` and scrubs the URL bar:
- **Bloomberg Terminal**: `http://127.0.0.1:8501/terminal?token=your-secret-token`
- **React 19 Command Center**: `http://127.0.0.1:8501/?token=your-secret-token`

### 4. Run the Offline Test & Static Hygiene Suites

```bash
# Full offline test suite (1,120+ passing offline / 1,179+ collected; works on macOS, Linux & Windows PowerShell)
python -m pytest tests/ -m "not live_data" -q

# Core financial & OMS invariants
python -m pytest \
  tests/test_core_invariants.py \
  tests/test_oms_cash_conservation.py \
  tests/test_oms_margin_maintenance.py \
  tests/test_backtest_theory_invariants.py \
  tests/test_wave1_quant_fixes.py \
  tests/test_wave2_financial_invariants.py -v
```

---

## Repository Layout

```text
nexus-quantos/
├── app.py                   # FastAPI ASGI entrypoint (Nexus QuantOS API v1.0.0)
├── main.py                  # Unified `quantos` CLI entrypoint (29 subcommands)
├── cron_runner.py           # Scheduled Taipei pipelines, heartbeats & WAL-safe SQLite backups
├── core/                    # Core engines (oms/, market_spec, hrp_optimizer, pit_engine, BL, DSR, chart_engine)
├── api/                     # 8 FastAPI domain routers, 14 API services, pure-ASGI auth
├── taiwan_strategy/         # T+1 portfolio backtester, walk-forward, scoring, risk & DB schema
├── pipelines/               # 59 domain technical, harmonic, pattern, scanner & WFO modules
├── frontend/                # terminal.html (4-tile workspace) + React 19 SPA (frontend/app/)
├── examples/                # quickstart_flagship_tour.py + frozen real TWSE demo_snapshot/
├── tools/                   # Backfill, lakehouse migration, decision dashboard & 7 CI ratchets
├── scripts/                 # Demo snapshot seeder/cleaner & Taipei scheduler helpers
├── research/                # Signal-edge & factor validation research suites
├── tests/                   # 1,195+ collected pytest unit, contract, property-fuzz & invariant tests
├── config/                  # TWSE/TPEx ISIN security master & exchange trading calendar
├── docs/                    # Architecture, Invariants, Operations, DB schema & visual assets
├── CITATION.cff             # Structured software & foundational literature citations
├── CONTRIBUTING.md          # Invariant rules & local CI verification guide
├── Dockerfile & docker-compose.yml
└── .github/workflows/ci.yml # 4-job DAG CI: hygiene, frontend, test, docker
```

---

## Quantitative Discipline & Foundational Literature

- **Conservative Intrabar Policy**: Same-bar SL/TP collisions default to `sl_first` (`BacktestConfig.intrabar_policy = "sl_first"`). `"nearest_open"` is retained strictly for A/B sensitivity checks.
- **Confidence-to-Kelly Tilt**: `calc_kelly_confidence_multiplier` clips heuristic confidence scores into `[0.55, 0.85]` as a bounded sizing tilt rather than an uncalibrated probability.
- **Live-Data Boundary**: Integration tests requiring local multi-gigabyte SQLite tables (`margin_daily`, TDCC, broker branches) are marked `@pytest.mark.live_data` so they fail closed without fabricating market data while keeping default CI (`-m "not live_data"`) 100% deterministic on a fresh clone.
- **Foundational Literature Implemented**:
  - Almgren, R., & Chriss, N. (2000). *Optimal Execution of Portfolio Transactions*. Journal of Risk, 3(2), 5–39.
  - Bailey, D. H., & López de Prado, M. (2014). *The Deflated Sharpe Ratio: Correcting for Selection Bias, Backtest Overfitting and Non-Normality*. Journal of Portfolio Management, 40(5), 94–107.
  - Black, F., & Litterman, R. (1992). *Global Portfolio Optimization*. Financial Analysts Journal, 48(5), 28–43.
  - Cartea, Á., Jaimungal, S., & Penalva, J. (2015). *Algorithmic and High-Frequency Trading*. Cambridge University Press.
  - Condat, L. (2016). *Fast Projection onto the Simplex and the $\ell_1$ Ball*. Mathematical Programming, 158(1), 575–585.
  - López de Prado, M. (2016). *Building Diversified Portfolios that Outperform Out-of-Sample*. Journal of Portfolio Management, 42(4), 59–69.
  - López de Prado, M. (2018). *Advances in Financial Machine Learning* (Ch. 7 & Ch. 12: Combinatorial Purged Cross-Validation). Wiley.

---

## Disclaimer & License

This software is provided for **educational, quantitative research, and financial-engineering portfolio demonstration purposes only**. It does **not** constitute investment or financial advice. Trading equities, derivatives, or cryptocurrencies involves substantial risk of loss.

Released under the [MIT License](LICENSE).
