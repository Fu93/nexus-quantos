@echo off
rem 盤前情報與開盤預測晨報 (台北交易日 08:30) — pre_market.py 深度頁 + LINE
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% scripts\taipei_job.py --job premarket >> logs\premarket_task.log 2>&1
