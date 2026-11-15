@echo off
chcp 65001 >nul 2>nul
setlocal EnableExtensions
cd /d "%~dp0"
title CustomerAgent status
set "PYTHONIOENCODING=utf-8"

echo ============================================================
echo  1. process
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*app.py*' }; if ($p) { $p | ForEach-Object { '  pid={0}  started={1}' -f $_.ProcessId, $_.CreationDate } } else { '  [DOWN] no app.py process' }"

echo.
echo ============================================================
echo  2. which code is running (runtime identity line)
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path 'logs\app.log') { $l = Get-Content -Encoding UTF8 'logs\app.log' -Tail 6000 | Where-Object { $_ -match '_log_runtime_identity' } | Select-Object -Last 1; if ($l) { '  ' + $l } else { '  [none] no identity line in recent log' } } else { '  [none] logs\app.log missing' }"

echo.
echo ============================================================
echo  3. watchdog heartbeat (RSS / handles / browser processes)
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path 'logs\app.log') { $l = Get-Content -Encoding UTF8 'logs\app.log' -Tail 8000 | Where-Object { $_ -match 'RSS=' } | Select-Object -Last 6; if ($l) { $l | ForEach-Object { '  ' + $_ } } else { '  [none] no heartbeat yet (appears ~5 min after start)' } }"

echo.
echo ============================================================
echo  4. supervisor log (exit codes + restart count)
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path 'logs\supervisor.log') { Get-Content -Encoding UTF8 'logs\supervisor.log' -Tail 12 | ForEach-Object { '  ' + $_ } } else { '  [none] never started via the supervisor bat' }"

echo.
echo ============================================================
echo  5. native crash (logs\crash.log - only written on segv/abort)
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path 'logs\crash.log') { $t = Get-Content -Encoding UTF8 'logs\crash.log' -Tail 40; if ($t) { $t | ForEach-Object { '  ' + $_ } } else { '  [empty] no native crash recorded' } } else { '  [none] not created yet' }"

echo.
echo ============================================================
echo  6. thread exceptions (logs\stderr.log - used to be lost)
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path 'logs\stderr.log') { $l = Get-Content -Encoding UTF8 'logs\stderr.log' -Tail 4000 | Select-String -Pattern 'Traceback|Error' | Select-Object -Last 12; if ($l) { $l | ForEach-Object { '  ' + $_.Line } } else { '  [empty] no thread exception' } } else { '  [none] not created yet' }"

echo.
echo ============================================================
echo  7. app.log last 15 lines
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path 'logs\app.log') { Get-Content -Encoding UTF8 'logs\app.log' -Tail 15 | ForEach-Object { '  ' + $_ } }"

echo.
echo ============================================================
echo  8. log files
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem logs -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 12 | ForEach-Object { '  {0,-24} {1,12:N0}  {2}' -f $_.Name, $_.Length, $_.LastWriteTime }"

echo.
pause
exit /b 0
