@echo off
REM Local runner for tingsgu-monitor. ASCII only on purpose:
REM cmd.exe reads this file with the OEM code page, Chinese would be garbled.
setlocal
set HERE=%~dp0
cd /d "%HERE%.."

if not exist "%HERE%log" mkdir "%HERE%log"
set LOG=%HERE%log\session.log

set CONFIG=%HERE%..\config.local.json
set BARK_KEY=
if exist "%HERE%bark.txt" set /p BARK_KEY=<"%HERE%bark.txt"

REM UTF-8 log (otherwise Python writes cp936 and the log is unreadable in editors)
set PYTHONUTF8=1
REM No output buffering, so the log can be tailed while the session is running
set PYTHONUNBUFFERED=1

echo. >> "%LOG%"
echo ==== %date% %time% start ==== >> "%LOG%"

if not defined BARK_KEY (
  echo [ERROR] bark.txt is empty or missing, nothing to push to >> "%LOG%"
  echo ==== %date% %time% abort ==== >> "%LOG%"
  exit /b 1
)

"C:\Python314\python.exe" tingsgu_monitor.py >> "%LOG%" 2>&1

echo ==== %date% %time% end (exit %ERRORLEVEL%) ==== >> "%LOG%"
endlocal
