@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
title CustomerAgent - self check
cd /d "%~dp0"

echo ============================================================
echo  CustomerAgent 自检
echo  workdir : %CD%
echo ============================================================

rem ---- 找解释器（与 启动.bat 同一套规则）----
set "PY="
call :try ".venv\Scripts\python.exe"
if not defined PY call :try "..\Customer-Agent\.venv\Scripts\python.exe"
if not defined PY call :try "..\CustomerAgent\.venv\Scripts\python.exe"
if not defined PY call :try "..\Customer-Agent-main\.venv\Scripts\python.exe"
if not defined PY call :try "python"
if not defined PY call :try "py -3"
if not defined PY goto :nopython
echo  python  : %PY%

for /f "usebackq tokens=*" %%L in (`findstr /r /c:"^BUILD_TAG" "utils\build_tag.py"`) do set "TAGLINE=%%L"
if defined TAGLINE echo  tag     : %TAGLINE%
echo.

rem 默认全量（含回归测试）；加 quick 参数只看部署是否完整
set "MODE="
if /i "%~1"=="quick" set "MODE=--quick"
%PY% scripts\selfcheck.py %MODE%
set "SC=%ERRORLEVEL%"

echo.
if "%SC%"=="0" (
  echo  自检通过，可以启动：启动.bat
) else (
  echo  自检未通过：按上面 FAIL 的行修；常见原因是目录没同步全（跑 一键更新到运行目录.bat）
)
pause
exit /b %SC%

:try
if defined PY exit /b
%~1 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b

:nopython
echo [ERROR] 找不到能用的 python（试过 .venv 和 PATH 上的 python/py）
pause
exit /b 1
