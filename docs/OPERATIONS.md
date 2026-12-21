# Nexus QuantOS — Operations & Deployment Guide

## 1. Local Development

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[web,dev]"

# Optional: build the React 19 Command Center SPA (output -> frontend/dist)
cd frontend/app && npm ci && npm run build && cd ../..

# Start API + Terminal + SPA on port 8501 (matches Docker)
python main.py serve --host 127.0.0.1 --port 8501
# Or directly with uvicorn:
python -m uvicorn app:app --host 127.0.0.1 --port 8501
```

## 2. Docker Compose Deployment

```bash
docker compose up --build quantos-web
```

- Web / Terminal / API: `http://127.0.0.1:8501/terminal`
- React 19 Command Center: `http://127.0.0.1:8501/`
- Health Probe: `http://127.0.0.1:8501/health`
- Lakehouse worker: `docker compose up -d quantos-worker`
- Scheduled daily scan profile: `docker compose --profile cron up -d daily-scan`

## 3. Environment Variables

Copy `.env.example` to `.env`. Key runtime controls:

| Variable | Required | Purpose |
|---|---|---|
| `QUANTOS_API_TOKEN` | Required if binding non-loopback (`0.0.0.0`) | Bearer / `X-API-Token` authentication for all `/api/*` and WebSocket endpoints |
| `TZ` | Recommended (`Asia/Taipei`) | Aligns scheduled logs with TWSE/TAIFEX trading hours |
| `LINE_CHANNEL_ID` / `LINE_CHANNEL_SECRET` / `LINE_USER_ID` | Optional | LINE push notifications via `cron_runner.py` |

## 4. Scheduled Jobs & WAL-Safe Backups (`cron_runner.py`)

```bash
python cron_runner.py twse       # Post-market TW equity pipeline (trading days 14:35 TST)
python cron_runner.py intraday   # Intraday entry-zone alerts (09:55 / 12:25 TST)
python cron_runner.py crypto     # Crypto futures pipeline (08:30 / 14:30 / 22:30 TST)
python cron_runner.py paper      # Daily paper-trading settlement (01:00 TST)
python cron_runner.py weekly     # Forward-validation weekly report (Fri 18:00 TST)
```

`cron_runner.py` writes atomic per-task heartbeats (`data/health/heartbeat.json`) and backs up irreplaceable SQLite databases using the SQLite Online Backup API (WAL-safe, 14-day rotation; weekly rotation for large `institutional.db`).
