# Nexus QuantOS — System Architecture

## 1. Design Philosophy

Nexus QuantOS is engineered around three non-negotiable principles:

1. **Fail-Closed Over Synthetic Defaults**: Missing market bars, uninitialized SQLite tables, or missing volatility/ADV inputs propagate explicit `DATA_UNAVAILABLE` states or raise `ValueError`. No engine is permitted to fabricate prices, fundamentals, or decay half-lives.
2. **Single Source of Truth (SSOT)**: Statutory commission/tax rates, TWSE/TPEx tick meshes, TAIFEX margin parameters, and Almgren–Chriss impact coefficients live in `core/trading_constants.py` and `core/tick_mesh.py`. All runtime SQLite connections pass through `core/db_helper.py` (WAL, `busy_timeout`, retry, read-only URI).
3. **Adversarial Invariant Testing**: Financial accounting invariants (cash conservation, margin maintenance, overfill prevention, tick alignment, intrabar collision order, and Bailey–López de Prado DSR dimensionality) are locked down by deterministic unit tests rather than assumed.

---

## 2. Subsystem Topology

```mermaid
flowchart TB
    subgraph Core["core/ (Quantitative Core & OMS)"]
        UE["unified_engine.py\nUnifiedAssetEngine"]
        OMS["core/oms/\nOrder · StateMachine · RiskGate · Router · AlgoExecutor"]
        FRIC["trading_constants.py\ninstitutional_friction_engine.py · trading_friction.py"]
        OPT["portfolio_optimizer.py (Black-Litterman + KKT Simplex)\nfactor_orthogonalization.py (Lowdin / Gram-Schmidt)"]
        CHR["chart_engine.py\n2K Matplotlib PNG + TradingView HTML"]
    end

    subgraph Strat["taiwan_strategy/ & pipelines/ (Signals, Backtest & Operational Pipelines)"]
        BT["taiwan_strategy/backtest/engine.py\nT+1 Open · SL-First · Queue Depletion"]
        PIT["core/pit_engine.py\nTWSE Art. 36 Statutory Filing PIT Gate"]
        WF["taiwan_strategy/backtest/walkforward.py"]
        PIPE["pipelines/ (59 modules)\nTechnical · Harmonics · Crypto · WFO · Watchdog"]
    end

    subgraph API["api/ (FastAPI — 8 Routers, 126+ Endpoints)"]
        AUTH["api/auth.py\nPure-ASGI Two-Tier Token Auth"]
        GUARD["api/services/terminal_symbol_guard.py\nPath & Body Symbol Identity Gate"]
        RTRS["health · tasks · streams · market · signals · views · charts · terminal"]
    end

    subgraph UI["frontend/ (Dual Presentation Surfaces)"]
        TERM["terminal.html (552 KB) + terminal_fdc3.js\n4-Tile Bloomberg-Style Workspace"]
        SPA["frontend/app/\nReact 19 · TypeScript 5.8 · Vite 6 · ECharts 5 · Zod 4"]
    end

    Core --> API
    Strat --> API
    API --> UI
```

---

## 3. Security & Reliability Boundaries

| Boundary | Module | Behavior |
|---|---|---|
| **Network Exposure** | `api/auth.py` | Loopback (`127.0.0.1`, `::1`, `localhost`) runs zero-friction; non-loopback binds refuse startup (`ApiBindRefused`) unless `QUANTOS_API_TOKEN` is set. Pure ASGI middleware protects both HTTP and WebSocket scopes using `secrets.compare_digest`. |
| **Symbol Identity** | `api/services/terminal_symbol_guard.py` | App-level dependency validates JSON body symbols and path symbols against `config/security_master_instruments.json` (404 unknown/non-tradable vs. 503 registry unavailable vs. 200 `DATA_UNAVAILABLE`). |
| **Order State Machine** | `core/oms/state_machine.py` | Strictly unidirectional transitions (`PENDING -> SUBMITTED -> PARTIAL_FILLED -> FILLED/CANCELLED/REJECTED`), cumulative VWAP tracking, atomic `OVERFILL_GUARD`, and UTC+8 timestamps. |
| **Test Isolation** | `core/data_router.py` | `[TEST POLLUTION GUARD]` raises `RuntimeError` if any test thread attempts to mutate production `data/tw_cache`. |

---

## 4. Presentation Layer Consolidation

- **Primary Interactive Terminal**: `/terminal` (`frontend/terminal.html` + `frontend/terminal_fdc3.js`) — offline-capable, zero-CDN 4-tile institutional workspace.
- **Primary Modern SPA**: `/` (`frontend/app/` built to `frontend/dist/`) — Zero-CDN React 19 Command Center with 6 consolidated hubs (`Overview`, `Signals`, `ChartStudio`, `Execution`, `ResearchHub` [4 sub-tabs], `OpsHub` [2 sub-tabs]).
- **Compiled Report**: `/decision` (`tools/build_decision_dashboard.py`) — static decision matrix & 2K chart report.
- **Fallback Landing**: `frontend/index.html` — lightweight zero-CDN redirect card shown only when `frontend/dist/` has not been built yet.
