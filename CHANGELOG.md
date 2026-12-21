# Changelog

All notable changes to Nexus QuantOS are documented here.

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
