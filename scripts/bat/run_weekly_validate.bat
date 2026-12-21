@echo off
rem 加密前向驗證週報 (台北週五 18:00) — 統一走 cron_runner(UTF-8 子行程環境 + logs/weekly_YYYYMMDD.log)
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% scripts\taipei_job.py --job weekly >> logs\weekly_validate.log 2>&1
