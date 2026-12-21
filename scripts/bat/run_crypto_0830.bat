@echo off
rem 加密合約掃描 (台北 08:30) — wrapper 等到目標時間或執行 catch-up。
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% scripts\taipei_job.py --job crypto_0830 >> logs\crypto_0830_task.log 2>&1
