@echo off
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
rem Derive the repository root from this launcher, so moving the checkout cannot
rem silently send scheduled tasks to a stale copy.
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% cron_runner.py crypto >> logs\crypto_task.log 2>&1
