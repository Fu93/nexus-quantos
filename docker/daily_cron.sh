#!/usr/bin/env bash
# docker/daily_cron.sh
# Container Daily Scan & Maintenance Cron Task (Fail-Closed Exit Propagation)
set -uo pipefail

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting QuantOS Container Daily Maintenance..."

scan_rc=0
backup_rc=0

python main.py scan --mode funnel || scan_rc=$?
if [ "$scan_rc" -ne 0 ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ERROR] Daily funnel scan exited with code ${scan_rc}" >&2
fi

python cron_runner.py backup || backup_rc=$?
if [ "$backup_rc" -ne 0 ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ERROR] WAL-safe SQLite backup exited with code ${backup_rc}" >&2
fi

if [ "$scan_rc" -ne 0 ] || [ "$backup_rc" -ne 0 ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] [FAILED] Daily Maintenance finished with errors (scan=${scan_rc}, backup=${backup_rc})." >&2
  exit 1
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Daily Maintenance Completed cleanly."
