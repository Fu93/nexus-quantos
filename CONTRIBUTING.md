# Contributing to Nexus QuantOS

Thank you for your interest in contributing to **Nexus QuantOS**. Because this codebase enforces institutional quantitative invariants, all changes must preserve financial accounting correctness, fail-closed semantics, and static hygiene ratchets.

---

## Core Engineering Rules

1. **Fail-Closed Over Synthetic Data**: Never synthesize fake market prices, artificial decay series, or placeholder volatility/ATR numbers (`price * 0.02`) when a data source is unavailable. Return explicit `DATA_UNAVAILABLE` / `INSUFFICIENT_DATA` payloads or raise `ValueError`.
2. **Single Source of Truth (SSOT)**:
   - Statutory TWSE/TPEx/TAIFEX tax rates, broker discount defaults, and futures margins live exclusively in `core/trading_constants.py`.
   - Risk-free rate defaults live in `core/macro_params.py`.
   - Runtime SQLite connections must go through `core/db_helper.py` (`get_db_connection` / `db_session`). Direct `sqlite3.connect` in production code fails CI (`tools/audit_raw_sqlite.py`).
3. **Zero-Emoji & Encoding Hygiene**: Production and test code must pass `python -m tools.audit_zero_emoji` (prevents CP950/stream encoding breaks on Windows hosts) and contain zero `U+FFFD` replacement characters.
4. **No Unsafe Deserialization**: `pickle.load`, `eval`, and `exec` are prohibited across runtime paths. Use Parquet, JSON, SQLite, or native LightGBM text models.

---

## Local Verification Checklist

Before opening a Pull Request, run the same checks enforced by `.github/workflows/ci.yml`:

```bash
# 1. Install editable package with web & dev extras
pip install -e ".[web,dev]"
# The browser tests use an installed Chrome or Chromium when available.
# Otherwise install the Playwright headless browser once before working offline.
python -m playwright install --only-shell chromium

# 2. Run Ruff security lint & all 7 static hygiene ratchets
ruff check --select E9,F63,F7,F82,S102,S301,S307,S501,S506,S602 core api taiwan_strategy pipelines app.py main.py cron_runner.py
python -m tools.audit_zero_emoji
python -m tools.audit_name_resolution
python -m tools.audit_fail_open_excepts
python -m tools.audit_raw_sqlite
python -m tools.audit_orphan_modules
python -m tools.audit_test_collection
python -m tools.audit_terminal_integrity

# 3. Run the offline quantitative invariant suite & 7-pillar tour
PYTHONPATH=. PYTHONUTF8=1 pytest tests/ -m "not live_data" -q
python examples/quickstart_flagship_tour.py

# 4. If touching frontend/app/, verify TypeScript, Vitest & Vite production build
cd frontend/app && npm ci && npm test && npm run build
```

To check the standalone terminal, run
`python -m pytest -q tests/test_terminal_playwright.py tests/test_exhaustive_terminal_audit.py`.
Each module starts a disposable paper account and server on a free loopback port.
The tests seed historical data, block external browser requests and check real
downloads, keyboard navigation, language switching and cash reconciliation.
They do not require account credentials or a server running in your workspace.
