@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
cd /d "%~dp0"
title install autostart

rem ============================================================
rem  Register supervisor as a scheduled task (run at logon).
rem
rem  Why a scheduled task and not a Windows service: this is a PyQt
rem  GUI app and must run inside a user session. As a service there is
rem  no desktop and the window never appears.
rem
rem  NOTE: RDP LOGOFF still kills the app and this supervisor.
rem        On the server use "disconnect", not "sign out".
rem ============================================================

net session >nul 2>&1
if errorlevel 1 (
    echo.
    echo [NEED ADMIN] right click this file and choose "Run as administrator".
    echo.
    pause
    exit /b 1
)

set "TASK=CustomerAgent"

rem take the supervisor path from the first .bat in this folder named supervisor,
rem so a renamed copy still works
set "TR=%~dp0"
for %%F in ("%~dp0*.bat") do (
    findstr /c:"@CA_SUPERVISOR@" "%%~fF" >nul 2>nul && set "TR=%%~fF"
)
if "%TR%"=="%~dp0" (
    echo.
    echo [ERROR] supervisor bat not found in this folder.
    echo         put ????.bat next to this script.
    pause
    exit /b 1
)

echo registering scheduled task %TASK%
echo   trigger : at user logon
echo   target  : %TR%
echo.

schtasks /Create /TN "%TASK%" /TR "\"%TR%\"" /SC ONLOGON /RL HIGHEST /F
if errorlevel 1 (
    echo.
    echo [FAILED] schtasks returned an error, paste the message above.
    pause
    exit /b 1
)

echo.
echo [OK] task created. It will start at next logon.
echo.
echo run now     : schtasks /Run /TN "%TASK%"
echo query       : schtasks /Query /TN "%TASK%" /V /FO LIST
echo uninstall   : run the uninstall script
echo.
choice /c YN /n /m "start it now? (Y/N) "
if errorlevel 2 goto :done
schtasks /Run /TN "%TASK%"
echo started - see logs\supervisor.log

:done
echo.
pause
exit /b 0