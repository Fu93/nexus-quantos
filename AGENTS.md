# Nexus QuantOS — Agent Operating Manual

This repo is large (`core/` ~165 modules, plus `api/`, `taiwan_strategy/`, `pipelines/`, `frontend/`). Do not scan or rewrite the whole tree. Work in a **vertical slice**: one invariant, one engine, matching tests, then stop.

Canonical protocol: `docs/INVARIANTS.md` and `CONTRIBUTING.md`. Tests passing is not enough if a financial invariant is violated.

## Map (authoritative live code)

| Path | Role |
|---|---|
| `core/` | Engines: risk, OMS, data, arb, factors, calendar, chart engine |
| `core/oms/` | Orders, risk gate, router, allocator |
| `api/` | FastAPI + `api/services/` (8 routers, 14 services) |
| `taiwan_strategy/` | TW live scanner, T+1 backtest, WFO, risk ledger |
| `pipelines/` | Technical, harmonic, pattern, scanner & fundamental jobs |
| `frontend/app/` | Vite/React 19 Command Center SPA (`frontend/terminal.html` for 4-tile terminal) |
| `tests/` | Pytest (`-m "not live_data"` offline suite) |
| `cron_runner.py`, `pipelines/daily_refresh_fund.py` | Production scheduled jobs |

## Do not treat as live product (unless asked)

- `.tmp/`, `logs/`, `__pycache__/`, `data/`, `reports/`, `price_cache/` (gitignored runtime state)
- `examples/demo_snapshot/` (frozen real historical fixtures for offline tour & demo seeder)

## Source of truth

- Live engine is **`.py`**, not `.pyc`. Do not reintroduce `core/*.pyc` or bytecode-first import.
- TW timezone / session: `core/market_time.py`, `core/trading_calendar.py`, `config/trading_calendar.json`.
- Friction & statutory rates: `core/trading_constants.py` (spot sell tax 0.3%, ETF 0.1%, day-trade 0.15%, 2-sided index futures tax 0.002%).

## How to change code

1. Name the invariant or bug. Read the target module + its callers + existing tests.
2. Fail closed: missing data → raise or `DATA_UNAVAILABLE`. Never synthesize prices/fundamentals.
3. Add or extend **negative tests** in `tests/` (naked sell, capital bounds, tax, same-bar stop, DSR units).
4. Run focused pytest, not the universe: `pytest tests/test_quant_oms_invariants.py -q` plus any new file.
5. Do not expand scope into neighboring engines, docs, or refactors.

## Prompt shapes that work here

- “Fix naked-sell in `core/oms/risk_gate.py` and add a negative test.”
- “Audit `core/pairs_arbitrage_engine.py` against friction + MTM invariants only.”
- “CI hygiene job: missing test files vs `.github/workflows/ci.yml`.”
