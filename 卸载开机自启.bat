@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
cd /d "%~dp0"
title uninstall autostart

net session >nul 2>&1
if errorlevel 1 (
    echo.
    echo [NEED ADMIN] right click this file and choose "Run as administrator".
    echo.
    pause
    exit /b 1
)

set "TASK=CustomerAgent"
schtasks /End /TN "%TASK%" >nul 2>nul
schtasks /Delete /TN "%TASK%" /F
if errorlevel 1 (
    echo.
    echo [INFO] task %TASK% not found (probably never installed).
) else (
    echo.
    echo [OK] autostart removed.
)
echo.
pause
exit /b 0