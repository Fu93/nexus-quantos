@echo off
rem 盤中進場區提醒 (台北 09:55) — wrapper 等到目標時間或執行 catch-up。
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% scripts\taipei_job.py --job intraday_am >> logs\intraday_am_task.log 2>&1
