@echo off
rem 紙上交易日誌 (每日 01:00) — 取代舊 Linux paper_v2_scheduler, 讀 crypto_signals.db 近3天訊號模擬追蹤
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% cron_runner.py paper >> logs\paper_daily_task.log 2>&1
