@echo off
rem @CA_SUPERVISOR@  <- marker used by the autostart installer, do not remove
chcp 65001 >nul 2>nul
setlocal EnableExtensions EnableDelayedExpansion
title CustomerAgent-Supervisor
cd /d "%~dp0"

rem ============================================================
rem  Supervisor: restart app.py whenever it dies.
rem
rem  Why: app.log shows this box was rebooted / powered off more
rem  than 20 times between 11-02 and 11-13. Every reboot, RDP logoff
rem  or closed console kills python.exe instantly - app.log just stops
rem  with no traceback. Code cannot survive that, so we watch it from
rem  outside and record every exit code in logs\supervisor.log.
rem
rem  rc = 0    -> you closed it on purpose, do not restart (supervisor exits)
rem  rc <> 0   -> crashed / killed, restart after a short delay
rem               (delay grows if it keeps dying, max 120s)
rem
rem  This file is ASCII + CRLF on purpose: cmd.exe mis-parses
rem  non-ASCII batch content on some code pages.
rem ============================================================

set "PY="
call :try ".venv\Scripts\python.exe"
if not defined PY call :try "..\Customer-Agent\.venv\Scripts\python.exe"
if not defined PY call :try "..\CustomerAgent\.venv\Scripts\python.exe"
if not defined PY call :try "..\Customer-Agent-main\.venv\Scripts\python.exe"
if not defined PY call :try "python"
if not defined PY call :try "py -3"
if not defined PY goto :nopython

if not exist "logs" mkdir "logs"
set "SUP=logs\supervisor.log"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

echo ============================================================
echo  CustomerAgent supervisor
echo  workdir : %CD%
echo  python  : %PY%
echo  log     : %SUP%
echo  stop    : close this window, or exit the app (rc=0 will not restart)
echo ============================================================

set /a FAILS=0
set /a WAIT=5

:loop
for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "Get-Date -Format 'yyyy-MM-dd HH:mm:ss'"`) do set "TS=%%T"
echo [%TS%] supervisor: start app.py >>"%SUP%"
rem self-test hook: if CA_APP_CMD is set it replaces app.py (do not set in production)
if defined CA_APP_CMD (
    %CA_APP_CMD%
) else (
    %PY% app.py
)
set "RC=!ERRORLEVEL!"

for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "Get-Date -Format 'yyyy-MM-dd HH:mm:ss'"`) do set "TS=%%T"

if "!RC!"=="0" (
    echo [!TS!] supervisor: app.py exited rc=0, treated as manual stop, supervisor ends >>"%SUP%"
    echo.
    echo  app exited normally ^(rc=0^), supervisor ends.
    call :sleep 5
    exit /b 0
)

set /a FAILS+=1
echo [!TS!] supervisor: app.py exited rc=!RC! ^(failure !FAILS!^), restart in !WAIT!s >>"%SUP%"
echo.
echo  [supervisor] app died rc=!RC!, restarting in !WAIT!s ^(failure !FAILS!^)
call :sleep !WAIT!

if !FAILS! GEQ 3 set /a WAIT=15
if !FAILS! GEQ 5 set /a WAIT=30
if !FAILS! GEQ 8 set /a WAIT=60
if !FAILS! GEQ 12 set /a WAIT=120
goto loop

:sleep
rem do NOT use timeout: under a scheduled task / no console it fails with
rem "input redirection is not supported" and the loop becomes a busy loop.
set /a _S=%~1+1
ping -n %_S% 127.0.0.1 >nul 2>nul
exit /b 0

:try
set "CAND=%~1"
if "%CAND%"=="" exit /b 1
echo %CAND% | find "\" >nul
if not errorlevel 1 if not exist "%CAND%" exit /b 1
%CAND% -c "import PyQt6" >nul 2>nul
if errorlevel 1 exit /b 1
set "PY=%CAND%"
exit /b 0

:nopython
echo.
echo [ERROR] no python with PyQt6 found for this folder.
echo         run "uv sync" here, or place this folder next to an existing .venv
echo.
pause
exit /b 1