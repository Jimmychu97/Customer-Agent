@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
title 回滚 - 序列号修复 20261109
cd /d "%~dp0"

echo ============================================================
echo  回滚：把 6 个文件恢复成部署前的版本
echo ============================================================
echo.

set "DST=%~1"
if not defined DST if exist "..\Customer-Agent\app.py" set "DST=..\Customer-Agent"
if not defined DST if exist "..\CustomerAgent\app.py" set "DST=..\CustomerAgent"
if not defined DST if exist "..\Customer-Agent-main\app.py" set "DST=..\Customer-Agent-main"
if defined DST for %%i in ("%DST%") do set "DST=%%~fi"
if not defined DST (
  set /p DST= 请粘贴运行目录完整路径: 
)
if not exist "%DST%\app.py" (
  echo [错误] "%DST%\app.py" 不存在，这不是运行目录。
  pause & exit /b 1
)

rem ---- 找最近一次备份 ----
set "BK="
for /f "delims=" %%D in ('dir /b /ad /o-d "%DST%\temp\backup_snfix_*" 2^>nul') do (
  if not defined BK set "BK=%DST%\temp\%%D"
)
if not defined BK (
  echo [错误] 没找到 %DST%\temp\backup_snfix_*，无法回滚。
  pause & exit /b 1
)
echo  使用备份: %BK%
if not exist "%BK%\Message\handlers\voucher\orders_mixin.py" (
  echo [错误] 备份目录里没有源文件，无法回滚。
  pause & exit /b 1
)
echo.
echo  即将把 6 个文件恢复成备份版本，按任意键继续（Ctrl+C 取消）...
pause >nul

for %%F in (orders_mixin.py ship_mixin.py flows_mixin.py state_mixin.py state.py texts_mixin.py) do (
  if exist "%BK%\Message\handlers\voucher\%%F" (
    copy /y "%BK%\Message\handlers\voucher\%%F" "%DST%\Message\handlers\voucher\%%F" >nul
    echo   恢复 %%F
  ) else (
    echo   [警告] 备份里没有 %%F，跳过
  )
)
if exist "%DST%\Message\handlers\voucher\__pycache__" (
  del /q "%DST%\Message\handlers\voucher\__pycache__\*.pyc" >nul 2>nul
)
echo.
echo  回滚完成，请重新启动 %DST%\启动.bat
pause
endlocal
exit /b 0
