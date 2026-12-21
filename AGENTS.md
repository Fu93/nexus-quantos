# Nexus QuantOS — Agent Operating Manual

This repo is large (`core/` ~145 modules, plus `api/`, `taiwan_strategy/`, `frontend/`, archives). Do not scan or rewrite the whole tree. Work in a **vertical slice**: one invariant, one engine, matching tests, then stop.

Canonical protocol: `.agents/skills/quant-audit-invariants/SKILL.md`. Tests passing is not enough if an invariant is violated.

## Map (authoritative live code)

| Path | Role |
|---|---|
| `core/` | Engines: risk, OMS, data, arb, factors, calendar |
| `core/oms/` | Orders, risk gate, router, allocator |
| `api/` | FastAPI + `api/services/` for terminal views |
| `taiwan_strategy/` | TW live scanner, backtest, risk ledger |
| `frontend/app/` | Vite/React terminal |
| `tests/` | Pytest (only `def test_` counts) |
| `cron_runner.py`, `daily_refresh_fund.py` | Production jobs |

## Do not treat as live product (unless asked)

- `_archive/`, `_archive/retired/`, `tools/recovered_candidates/`
- `.tmp/`, `logs/`, `__pycache__/`
- `docs/*AUDIT*` as current truth (dated snapshots; verify against code)
- Root one-off scripts unless they are the task

## Source of truth

- Live engine is **`.py`**, not `.pyc`. Do not reintroduce `core/*.pyc` or bytecode-first import.
- TW timezone / session: `core/market_time.py`, `core/trading_calendar.py`, `config/trading_calendar.json`.
- Friction: `core/trading_friction.py` (spot sell tax 0.3%, ETF 0.1%).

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
