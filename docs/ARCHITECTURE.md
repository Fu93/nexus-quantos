# Nexus QuantOS v2.1.0 — System Architecture

## 1. Design Philosophy

Nexus QuantOS is engineered around three non-negotiable institutional principles:

1. **Fail-Closed Over Synthetic Defaults**: Missing market bars, uninitialized SQLite tables, or missing volatility/ADV inputs propagate explicit `DATA_UNAVAILABLE` states or raise `ValueError`. No engine is permitted to fabricate prices, fundamentals, or decay half-lives.
2. **Single Source of Truth (SSOT)**: Statutory commission/tax rates, global exchange tick ladders (`TWSE`, `LSE`, `US`, `BINANCE_PERP`), TAIFEX margin parameters, and Almgren–Chriss impact coefficients live in `core/market_spec.py`, `core/trading_constants.py`, and `core/tick_mesh.py`. All runtime SQLite connections pass through `core/db_helper.py` (WAL, `busy_timeout`, retry, read-only URI).
3. **Adversarial & Cryptographic Verification**: Financial accounting invariants (cash conservation, solvency & deficit liability deduction, margin maintenance, overfill prevention, tick alignment, intrabar collision order, exact KKT simplex projection, SHA-256 audit chain tamper detection, and Bailey–López de Prado DSR dimensionality) are enforced by 1,190+ offline pytest tests, a 2,000-step OMS property fuzzer, Vitest frontend contract tests, Ruff security checks, and 7 static CI ratchets.

---

## 2. Subsystem Topology

```mermaid
flowchart TB
    subgraph Core["core/ (Quantitative Core, Global Microstructure & OMS)"]
        UE["unified_engine.py\nUnifiedAssetEngine"]
        MS["market_spec.py & trading_constants.py\nTWSE · LSE (SDRT+PTM) · US (RegNMS) · BINANCE_PERP"]
        OMS["core/oms/ (11 Modules)\nOrder · StateMachine · RiskGate · Router (RLock) · AlgoExecutor · SHA-256 EventLog"]
        OPT["portfolio_optimizer.py (Black-Litterman + Condat KKT)\nhrp_optimizer.py (Lopez de Prado HRP) · deflated_sharpe.py (DSR)"]
        CHR["chart_engine.py\n2K High-DPI PNG + Offline TradingView v5.2 HTML5 (EN / zh-TW)"]
    end

    subgraph Strat["taiwan_strategy/ & pipelines/ (Signals, Backtest, PIT & Purged-CV ML)"]
        BT["taiwan_strategy/backtest/engine.py\nT+1 Open · SL-First · Queue Depletion · PnL==dEquity"]
        PIT["core/pit_engine.py\nTWSE Art. 36 Statutory Filing PIT Gate"]
        ML["tools/train_alpha_model.py & taiwan_strategy/ml/alpha_model.py\nCombinatorialPurgedCV · Sidecar SHA-256 & Drift Guard"]
        PIPE["pipelines/ (59 Modules)\nTechnical · Harmonics · Crypto · WFO · Watchdog"]
    end

    subgraph API["api/ (FastAPI — 8 Routers, 126+ Endpoints)"]
        SEC["api/middleware/security.py\nSecurityHeaders · 2MiB Cap (413) · TokenBucket Rate Limit (429) · Sanitized 500s"]
        AUTH["api/auth.py\nPure-ASGI Two-Tier Token Auth (HTTP & WebSocket)"]
        GUARD["api/services/terminal_symbol_guard.py\nPath & Body Symbol Identity Gate"]
        RTRS["health · tasks · streams · market · signals · views · charts · terminal"]
    end

    subgraph UI["frontend/ (Dual Zero-CDN Presentation Surfaces)"]
        TERM["terminal.html + terminal_fdc3.js\n4-Tile Bloomberg Workspace (BL/HRP · SHA-256 Audit · MarketSpec)"]
        SPA["frontend/app/\nReact 19 · TS 5.8 · Vite 6 · ECharts 5 · Zod 4 · Vitest · Full ?lang=en i18n"]
    end

    Core --> API
    Strat --> API
    API --> UI
```

---

## 3. Security & Reliability Boundaries

| Boundary | Module | Behavior |
|---|---|---|
| **Network & Auth Exposure** | `api/auth.py` | Loopback (`127.0.0.1`, `::1`, `localhost`) runs zero-friction; non-loopback binds refuse startup (`ApiBindRefused`) unless `QUANTOS_API_TOKEN` is configured. Pure-ASGI middleware protects `/api/*`, `/decision`, `/media/charts/*`, `/reports/*`, `/docs`, `/redoc`, `/openapi.json`, and WebSocket scopes (including CSWSH Origin allowlist validation) via `secrets.compare_digest`. `/health` stays lightweight and unauthenticated for container probes; `/api/health` exposes full diagnostics. |
| **HTTP Perimeter Defense** | `api/middleware/security.py` | Outermost `SecurityHeadersMiddleware` (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `CSP`, conditional `HSTS`), streaming `RequestSizeLimitMiddleware` (2 MiB cap enforced on both `Content-Length` and chunked bodies, HTTP 413), O(1) LRU-capped `TokenBucketRateLimitMiddleware` (HTTP 429 + `Retry-After`), hardened static vendor traversal guard, and `sanitize_error_detail()` preventing raw exception leaks. |
| **Symbol Identity Gate** | `api/services/terminal_symbol_guard.py` | App-level dependency validates JSON body symbols and path symbols against `config/security_master_instruments.json` (`404` unknown/non-tradable vs `503` registry unavailable vs `200 DATA_UNAVAILABLE`). |
| **Thread-Safe OMS & Audit** | `core/oms/router.py`, `core/oms/event_log.py` | `threading.RLock()` guards mutable paper-broker, crypto-broker, and unified router state; equity deducts `deficit_liability_twd` while keeping risk-reducing closes unblocked; unidirectional FSM with atomic `OVERFILL_GUARD`; append-only SHA-256 hash-chained audit journal (`QUANTOS_OMS_JOURNAL_PATH`) with JSONL restart-safe reload and `0.01 TWD` tamper detection. |
| **ML Provenance & Drift** | `tools/train_alpha_model.py`, `taiwan_strategy/ml/alpha_model.py` | Reproducible date-grouped `CombinatorialPurgedCV` trainer writes tracked sidecar metadata (`models/alpha_xgboost_v1.meta.json`: `SHA-256`, training window, daily cross-sectional OOS Rank IC); runtime verifies actual file SHA-256 and surfaces `PROVENANCE_OK` / `STALE` status on `/api/health` and React OpsHub. |
| **Test Isolation** | `core/data_router.py` | `[TEST POLLUTION GUARD]` raises `RuntimeError` if any test thread attempts to mutate production `data/tw_cache`. |

---

## 4. Presentation Layer & Zero-Install Showcase

- **Zero-Install GitHub Pages Showcase**: `https://fu93.github.io/nexus-quantos/` (`docs/site/`) — interactive offline TradingView v5.2 HTML5 chart (`2330`), visual benchmark tearsheet, and architectural walkthrough with zero server setup.
- **Primary Interactive Terminal**: `/terminal` (`frontend/terminal.html` + `frontend/terminal_fdc3.js`) — offline-capable, zero-CDN 4-tile institutional workspace with pinned `[POP]`/`[MAX]` controls, Taipei (`TST`) clock, live BL/HRP side-by-side optimizer, SHA-256 OMS audit strip, and global `MarketSpec` friction quotes.
- **Primary Modern SPA**: `/` (`frontend/app/` built to `frontend/dist/`) — Zero-CDN React 19 Command Center with 6 consolidated hubs (`Overview`, `Signals`, `2K Chart Studio`, `Execution & Allocation`, `Performance & Research` [4 sub-tabs], `System Ops` [2 sub-tabs]), full bilingual `[EN / 繁中]` (`?lang=en`), dark/light WCAG themes, and Vitest contract coverage.
- **Compiled Report**: `/decision` (`tools/build_decision_dashboard.py`) — static decision matrix & 2K chart report.
