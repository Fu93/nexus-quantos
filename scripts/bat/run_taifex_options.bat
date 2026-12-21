@echo off
rem TAIFEX 選擇權日結算同步 (台北 18:10) — 統一走 cron_runner(UTF-8 子行程環境 + logs/taifex_options_sync_YYYYMMDD.log)
rem 僅寫入 data/institutional.db 的 taifex_options_daily 表，不推送 LINE。
set PYTHON=python
rem Do not let a test-run environment poison the scheduled process.
set "PYTEST_CURRENT_TEST="
set "PYTEST_RUNNING="
for %%I in ("%~dp0..\..") do set "SCRIPTS=%%~fI"
cd /d %SCRIPTS%
if not exist logs mkdir logs
%PYTHON% scripts\taipei_job.py --job taifex_options_sync >> logs\taifex_options_task.log 2>&1
