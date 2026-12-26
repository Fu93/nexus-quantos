# Nexus QuantOS v2.1.0 — Operations & Deployment Guide

## 1. Zero-Install Interactive Preview

Before installing anything locally, explore the live static showcase published on GitHub Pages:
- **GitHub Pages Flagship Showcase**: `https://fu93.github.io/nexus-quantos/` (embedded 100% offline TradingView v5.2 interactive chart + visual benchmark tearsheet)
- **Google Colab 7-Pillar Tour**: `examples/nexus_quantos_tour.ipynb`

---

## 2. Local Development

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[web,dev]"

# Verify all 7 institutional pillars offline (no server or DB required)
python examples/quickstart_flagship_tour.py

# Required on a fresh clone (frontend/dist is gitignored): test & build React 19 SPA
cd frontend/app && npm ci && npm test && npm run build && cd ../..

# Start API + 4-Tile Terminal + React 19 SPA on port 8501 (matches Docker)
quantos serve --host 127.0.0.1 --port 8501
# Or directly:
python main.py serve --host 127.0.0.1 --port 8501

# Standalone institutional CLI utilities
quantos friction --market LSE --side BUY --price 25 --shares 4000
quantos hrp --symbols 2330,2454,2317,2382 --days 120 --max-weight 0.30
quantos oms-audit
```

---

## 3. Docker Compose Deployment

```bash
# Set a strong API token first (fail-closed: compose refuses startup without QUANTOS_API_TOKEN)
# macOS / Linux:
export QUANTOS_API_TOKEN="your-secret-token"
# Windows PowerShell:
# $env:QUANTOS_API_TOKEN = "your-secret-token"

# Clean fail-closed production server (persists strategy.db inside quantos-data volume)
docker compose up --build quantos-web

# OR one-command pre-seeded Demo Snapshot server (12 real TWSE stocks + TAIEX)
docker compose --profile demo up --build quantos-demo
```

- **4-Tile Bloomberg Terminal**: `http://127.0.0.1:8501/terminal?token=your-secret-token`
- **React 19 Command Center**: `http://127.0.0.1:8501/?token=your-secret-token` (English UI: `&lang=en`)
- **Liveness Probe (Unauthenticated)**: `http://127.0.0.1:8501/health` (returns lightweight `{"status": "ok", "version": "2.1.0"}` for container healthchecks)
- **Full Diagnostics (Authenticated)**: `http://127.0.0.1:8501/api/health` (requires `X-API-Token` when `QUANTOS_API_TOKEN` is set; reports `ml_model_provenance`, `data_health`, `pytest`, and `schedules`)
- **Container Hardening**: Runs under `tini` PID 1 as non-root `quantos` (UID `10001`), read-only root-owned `/app` code & `/opt/venv` (writable only on `/app/data`, `/app/logs`, `/app/reports`, `/app/price_cache`), `cap_drop: [ALL]`, and `no-new-privileges:true`
- **Scheduled Daily Scan Profile**: `docker compose --profile cron up --build daily-scan` (`docker/daily_cron.sh` propagates non-zero exit codes fail-closed on scan or backup failure)
- **Container CLI**: `docker run --rm nexus-quantos:local quantos --help`

---

## 4. Environment Variables

Copy `.env.example` to `.env`. Key runtime controls:

| Variable | Required | Purpose |
|---|---|---|
| `QUANTOS_API_TOKEN` | Required if binding non-loopback (`0.0.0.0`) | Bearer / `X-API-Token` authentication for `/api/*`, `/decision`, `/media/charts/*`, `/reports/*`, `/docs`, and WebSocket endpoints |
| `QUANTOS_STRATEGY_DB_PATH` | Optional (set to `/app/data/strategy.db` in Docker Compose) | Overrides SQLite `strategy.db` (and sibling `strategy_factor.duckdb`) path for persistent container volume storage |
| `QUANTOS_OMS_JOURNAL_PATH` | Optional | Overrides the append-only SHA-256 OMS audit journal JSONL path (`data/oms_audit_journal.jsonl` by default) |
| `QUANTOS_CORS_ORIGINS` | Optional | Comma-separated explicit CORS origin allowlist (default: localhost loopback origins; also enforces WebSocket Origin CSWSH check) |
| `TZ` | Recommended (`Asia/Taipei`) | Aligns scheduled logs & terminal clock with TWSE/TAIFEX trading hours |
| `LINE_CHANNEL_ID` / `LINE_CHANNEL_SECRET` / `LINE_USER_ID` | Optional | LINE push notifications via `cron_runner.py` |

---

## 5. Scheduled Jobs & WAL-Safe Backups (`cron_runner.py`)

```bash
python cron_runner.py twse       # Post-market TW equity pipeline (trading days 14:35 TST)
python cron_runner.py intraday   # Intraday entry-zone alerts (09:55 / 12:25 TST)
python cron_runner.py crypto     # Crypto futures pipeline (08:30 / 14:30 / 22:30 TST)
python cron_runner.py paper      # Daily paper-trading settlement (01:00 TST)
python cron_runner.py weekly     # Forward-validation weekly report (Fri 18:00 TST)
python cron_runner.py backup     # WAL-safe SQLite Online Backup API snapshot
```

`cron_runner.py` writes atomic per-task heartbeats (`data/health/heartbeat.json`) and backs up irreplaceable SQLite databases using the SQLite Online Backup API (WAL-safe, 14-day rotation; weekly rotation for large `institutional.db`).
