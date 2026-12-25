# Changelog

All notable changes to Nexus QuantOS are documented here.

## [1.2.0] — Global MarketSpec, HRP, Cryptographic OMS Audit & Purged-CV ML

### Quantitative & Microstructure Architecture
- **Pluggable Multi-Market `MarketSpec` Registry (`core/market_spec.py`)**: Decoupled exchange-specific statutory friction, regulatory levies, and tick ladders across `TWSE`, `LSE` (0.50% buy-side SDRT + GBP 1 PTM levy above GBP 10k), `US` (RegNMS Rule 612 `$0.01/$0.0001` ticks + SEC Section 31 + FINRA TAF), and `BINANCE_PERP`, wired into `TaiwanFrictionEngine.evaluate_market_order_cost()` and exposed via `GET /api/market/specs` and `GET /api/market/friction_quote`.
- **Hierarchical Risk Parity (`core/hrp_optimizer.py`)**: Implemented Marcos López de Prado (2016) correlation-distance clustering, quasi-diagonalization seriation, recursive inverse-variance bisection, and exact KKT bounded simplex projection. Wired directly into `BlackLittermanOptimizer.optimize(objective="HRP")` and returned side-by-side (`hrp_comparison`) by `TerminalPortfolioService.optimize_portfolio()`.
- **Deterministic SHA-256 Hash-Chained OMS Audit Journal (`core/oms/event_log.py`)**: Append-only cryptographic audit ledger wired into `PaperBrokerClient` (fills, risk rejections, forced liquidations) and exposed via `GET /api/terminal/oms/audit_journal` with real-time chain verification and 0.01 TWD tamper detection.
- **2,000-Step Multi-Asset OMS Property Fuzzer (`tests/test_oms_property_fuzzing.py`)**: Caught and resolved two genuine production OMS defects:
  1. `core/oms/router.py` 2-decimal `avg_cost` truncation causing cumulative TWD asset conservation drift across repeated fills (upgraded to 8-decimal internal cost basis & unrounded `realized_pnl_twd` accumulation).
  2. `core/oms/risk_gate.py` & `core/oms/router.py` missing odd-lot rejection on `BUY_TO_COVER`, which previously allowed partial odd-lot covers to leave non-deliverable odd-lot short positions under TWSE rules.
- **Reproducible Purged-CV ML Training Pipeline (`tools/train_alpha_model.py`)**: End-to-end `CombinatorialPurgedCV` trainer over causal `dataset_builder` features producing sidecar provenance metadata (`models/alpha_xgboost_v1.meta.json`) audited for drift/staleness by `taiwan_strategy/ml/alpha_model.py::model_capability()`.

### Benchmarks & Verification
- Upgraded `scripts/generate_benchmark_report.py` and `docs/BENCHMARK_REPORT.md` with head-to-head **Black–Litterman vs HRP vs 1/N**, **Global MarketSpec Statutory Friction Matrix**, and **OMS SHA-256 Hash-Chain & Property Fuzzing** sections.

## [1.0.1] — UX, Performance, Security & Reproducibility Hardening
- Migrated React 19 Command Center to `BrowserRouter` + `/media/charts` mount, unblocking `/charts` (HTTP 200); reduced `echarts + vendor` JS bundle by **48.2%** (1,115.5 kB -> 578.2 kB) via `echarts/core` tree-shaking.
- Removed 14 legacy `ssl.CERT_NONE` bypasses, added WCAG AA light theme + `[EN / 繁中]` toggle (`?lang=en`), bilingual `README.zh-TW.md`, Colab notebook (`examples/nexus_quantos_tour.ipynb`), Hamilton exact integer share conservation in Almgren–Chriss slicing, and reproducible `docs/BENCHMARK_REPORT.md`.

## [1.0.0] — Public Flagship Release

### Core Quantitative & OMS Engine
- Unified multi-asset decision engine (`core/unified_engine.py`) with regime-adaptive dynamic weighting and fail-closed `DATA_UNAVAILABLE` propagation.
- 10-module OMS/EMS (`core/oms/`) with unidirectional state machine, atomic `OVERFILL_GUARD`, in-flight resource reservation, TAIFEX margin maintenance (`<100%` lockout, `<25%` forced liquidation), Almgren–Chriss optimal execution, and exact commission SSOT (`core/trading_constants.py`).
- Portfolio backtest engine (`taiwan_strategy/backtest/engine.py`) enforcing `T+1` open entry, TWSE discrete tick alignment prior to risk-cap checks, conservative `sl_first` intrabar SL/TP collision, monotonic long/short trailing stops, 90% short margin lockup, and exact `sum(pnl_net) == Δequity` reconciliation.
- Black–Litterman optimizer with exact KKT bounded simplex projection (`core/portfolio_optimizer.py`) and Bailey–López de Prado (2014) DSR/PSR validation (`core/deflated_sharpe.py`).

### Presentation, API & Operations
- 126+ FastAPI endpoints across 8 domain routers with app-level symbol identity guard and pure-ASGI two-tier authentication (`api/auth.py`).
- Dual UI surfaces: zero-CDN 4-tile **Taiwan Bloomberg Terminal** (`/terminal`) + **React 19 / TypeScript 5.8 / Vite 6 / ECharts 5 / Zod 4** Command Center (`frontend/app/`).
- Publication-grade 2K Matplotlib/mplfinance chart engine (`core/chart_engine.py`, 2462 × 1454 px) + TradingView interactive HTML output.
- Multi-stage non-root Docker image, opt-in frozen historical demo seeder (`scripts/seed_demo_snapshot.py`), and hardened 4-job GitHub Actions CI (`hygiene`, `frontend`, `test`, `docker`) with 1,085+ offline invariant & contract tests.
