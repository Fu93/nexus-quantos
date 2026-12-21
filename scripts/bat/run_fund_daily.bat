@echo off
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% scripts\taipei_job.py --job fund >> logs\fund_daily.log 2>&1
