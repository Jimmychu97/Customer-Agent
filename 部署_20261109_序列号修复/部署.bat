@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
title 部署 - 序列号修复 20261109
cd /d "%~dp0"

echo ============================================================
echo  部署：2026-11-09 09:24 旧序列号重复查询 / 新序列号不查询 修复
echo  本次只覆盖 6 个文件（Message\handlers\voucher\ 下）
echo ============================================================
echo.

rem ---- 1) 定位运行目录（含 app.py 的那个）----
set "DST=%~1"
if not defined DST if exist "..\Customer-Agent\app.py" set "DST=..\Customer-Agent"
if not defined DST if exist "..\CustomerAgent\app.py" set "DST=..\CustomerAgent"
if not defined DST if exist "..\Customer-Agent-main\app.py" set "DST=..\Customer-Agent-main"
if defined DST for %%i in ("%DST%") do set "DST=%%~fi"
if not defined DST (
  echo  没有自动找到运行目录（含 .venv ^+ temp\channel_shop.db ^+ app.py 的那个）
  set /p DST= 请粘贴运行目录完整路径: 
)
if not exist "%DST%\app.py" (
  echo [错误] "%DST%\app.py" 不存在，这不是运行目录。
  pause & exit /b 1
)
echo  运行目录: %DST%
if not exist "%DST%\Message\handlers\voucher\ship_mixin.py" (
  echo [错误] 目标里没有 Message\handlers\voucher\，目录结构不对。
  pause & exit /b 1
)

rem ---- 2) 备份将被覆盖的 6 个文件 ----
for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set "TS=%%T"
if not defined TS set "TS=backup"
set "BK=%DST%\temp\backup_snfix_%TS%"
echo  备份到  : %BK%
if not exist "%BK%\Message\handlers\voucher" mkdir "%BK%\Message\handlers\voucher" >nul 2>nul
for %%F in (orders_mixin.py ship_mixin.py flows_mixin.py state_mixin.py state.py texts_mixin.py) do (
  if exist "%DST%\Message\handlers\voucher\%%F" (
    copy /y "%DST%\Message\handlers\voucher\%%F" "%BK%\Message\handlers\voucher\%%F" >nul
  )
)
if not exist "%BK%\Message\handlers\voucher\orders_mixin.py" (
  echo [错误] 备份失败，已中止（不会改动运行目录）。
  pause & exit /b 1
)
echo  备份完成（回滚脚本会用到这个目录）

rem ---- 3) 覆盖 6 个文件 + 清掉旧 pyc ----
echo.
echo  正在覆盖文件...
for %%F in (orders_mixin.py ship_mixin.py flows_mixin.py state_mixin.py state.py texts_mixin.py) do (
  copy /y "Message\handlers\voucher\%%F" "%DST%\Message\handlers\voucher\%%F" >nul
  if errorlevel 1 (
    echo [错误] 复制 %%F 失败 - 程序可能还在运行，先关掉再重试。
    pause & exit /b 1
  )
  echo    OK  %%F
)
if exist "%DST%\Message\handlers\voucher\__pycache__" (
  del /q "%DST%\Message\handlers\voucher\__pycache__\*.pyc" >nul 2>nul
  echo   已清理 voucher\__pycache__\*.pyc
)

rem ---- 4) 自检 ----
echo.
echo  自检: scripts\selfcheck.py --quick
set "PYRUN=%DST%\.venv\Scripts\python.exe"
if not exist "%PYRUN%" set "PYRUN=python"
pushd "%DST%"
"%PYRUN%" scripts\selfcheck.py --quick
set "SC=%ERRORLEVEL%"
popd
if not "%SC%"=="0" (
  echo.
  echo [错误] 自检没通过。别启动，先看上面的 FAIL 行；
  echo        要退回原样就跑 回滚.bat "%DST%"
  pause & exit /b 1
)
echo  自检: PASS

echo.
echo ============================================================
echo  部署完成。请手动启动 %DST%\启动.bat
echo  回滚（如需）: 回滚.bat "%DST%"
echo ============================================================
pause
endlocal
exit /b 0
