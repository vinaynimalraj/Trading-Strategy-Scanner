@echo off
setlocal
REM Read-only STARTRADER morning workflow (28 FX pairs).
REM Keep this file in the same folder as morning_scan.py and refresh_mt5_history.py.
REM Do not run from a GitHub checkout containing credentials or account files.

cd /d "%~dp0" || exit /b 1
if not exist "reports" mkdir "reports"

echo.>> "reports\morning_scheduler.log"
echo ===== %date% %time% - refresh and scan started =====>> "reports\morning_scheduler.log"

py -3.12 refresh_mt5_history.py >> "reports\morning_scheduler.log" 2>&1
if errorlevel 1 (
    echo WARNING: history refresh command failed; scan will still validate freshness and reject unsafe data.>> "reports\morning_scheduler.log"
)

py -3.12 morning_scan.py >> "reports\morning_scheduler.log" 2>&1
set "SCANNER_EXIT=%ERRORLEVEL%"
echo ===== %date% %time% - morning scan ended, code %SCANNER_EXIT% =====>> "reports\morning_scheduler.log"
exit /b %SCANNER_EXIT%
