# Nexus QuantOS v2.2.0 — System Architecture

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
        SPA["frontend/app/\nReact 19 · TS 5.8 · Vite 6 · ECharts 5 · Zod 4 · Vitest · EN and zh-TW"]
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

## 4. Historical replay and presentation

The [demo command](../scripts/seed_demo_snapshot.py) builds one session in a private directory. It stages only the selected source modules, web assets and bundled observations. The scanner calls the strategy facade with a date cutoff. Each candidate records the first rule that decided its outcome. Each closing session stores its cash, holdings and equity independently of exit events.

| Surface | Input | What it shows |
|---|---|---|
| [Overview](../frontend/app/src/pages/Overview.tsx) | `demo_equity` joined by date to TAIEX | Common closing dates and an export of the rebased series |
| [Historical decisions](../frontend/app/src/components/DecisionReview.tsx) | `demo_decisions`, `demo_equity`, `demo_fills` and `trade_records` | Candidate outcomes, session coverage, net P&L and links to the exit ledger |
| [Chart Studio](../frontend/app/src/pages/ChartStudio.tsx) | Traded sessions, benchmark closes and a research card matched to the last observation | The price history can extend beyond the signal date. A research level is separate from a fill. |
| [Guided paper ticket](../frontend/terminal.html) | `/api/terminal/paper-quote/{code}` and the session's paper broker | Verified close, reference price, remaining buy capacity, receipts and the paper journal |
| [Static replay](site/index.html) | [Recorded case](site/case.js), English and Chinese PNG and HTML charts for 2330 and 2603 and local screenshots | Selected historical data and recorded examples. No API or brokerage connection is required. |

The [equity service](../api/services/equity_service.py) validates the run before exposing it. Exported tables include a run ID. For a candidate-to-exit match, also use the symbol and signal date. Several partial exits can belong to one position.

The sample index file has dates and closes only. Benchmark returns can use these closes. The separate [position sizing module](../core/regime_sizing_engine.py) requires index highs and lows for average true range. Its missing-history warning in offline chart generation reflects that limitation. No missing high or low is inferred from the close.

The React app, paper ticket and four-panel terminal share the `nexus_quantos_lang` preference. `?lang=en` or `?lang=zh-TW` overrides it for direct links. The standalone desk loads `terminal_locale.js`, translates the initial markup once, then interpolates message templates at render time. Source documents, names and user input remain intact. See [operations](OPERATIONS.md) for the build and workspace boundaries.

## 5. Technical analysis charts

[Chart Studio](../frontend/app/src/pages/ChartStudio.tsx) in Command Center and the [terminal](../frontend/terminal.html) command `2330 2K` both request `/api/terminal/chart/{code}`. The [router](../api/routers/charts.py) returns a generation ID with the metadata. Each client uses that ID to retrieve a matching PNG and HTML from the [publication cache](../api/services/chart_publication.py).

1. **Validate the observations.** [The renderer](../core/chart_engine.py) checks the instrument, requires strictly increasing trading dates, and matches the last close and date to the research card. The [JSON chart service](../core/chart_data_service.py) has a separate data request and shares the daily calculations. For comparisons, use the same input history and closing date.
2. **Calculate before slicing.** [Daily indicators](../core/chart_observations.py) calculate MA20/60/120, volume MA20, MACD and RSI across the available history. A 90-bar display can therefore show MA120. A symbol with only 90 observations cannot. A/D accumulates from the first displayed bar.
3. **Annotate the visible history.** The [harmonic detector](../pipelines/harmonic.py) checks the last 200 visible bars at most. The plot uses the latest complete XABCD pattern. D is a historical pivot. Its confirmation date is the fifth traded session after D. This overlay never writes to the signal or order ledgers.
4. **Render two views.** The PNG includes a same-date TAIEX comparison when possible. Foreign and investment trust lines cover contiguous observed reports. HTML supports re-anchoring AVWAP and aggregating weekly candles. Switching to weekly removes the daily indicator points and returning to daily restores them. The 3840 × 2160 download captures the interactive view.
5. **Publish the examples.** The [case exporter](../scripts/export_demo_case.py) renders both languages from a frozen replay. The [standalone builder](../scripts/build_offline_case.py) bundles those outputs for the same [public walkthrough](site/index.html).

[Chart observations](../tests/test_chart_observations.py) · [Cold-start API](../tests/test_chart_integration_and_zero_fake.py) · [Cache consistency](../tests/test_chart_publication.py) · [Browser and export checks](../tests/test_published_charts.py)
