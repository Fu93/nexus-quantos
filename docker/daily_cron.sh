#!/usr/bin/env bash
# docker/daily_cron.sh
# Container Daily Scan & Maintenance Cron Task
set -euo pipefail

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting QuantOS Container Daily Maintenance..."
python main.py scan --mode funnel || true
python cron_runner.py backup || true
echo "[$(date '+%Y-%m-%d %H:%M:%S')] Daily Maintenance Completed."
