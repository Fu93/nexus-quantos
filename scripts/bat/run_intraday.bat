@echo off
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
rem Task names TW_Intraday_0255UK / TW_Intraday_0425UK share this launcher.
rem Use scripts\taipei_job.py --job intraday_am|intraday_pm when the triggers are split.
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% cron_runner.py intraday >> logs\intraday_task.log 2>&1
