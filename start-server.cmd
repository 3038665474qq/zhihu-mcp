@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set TEMP=%~dp0.tmp
set TMP=%~dp0.tmp
if not exist "%TEMP%" mkdir "%TEMP%"

set PY=.venv\Scripts\python.exe
if not exist "%PY%" set PY=python

:loop
echo [zhihu-mcp] http://127.0.0.1:18060/mcp
echo [zhihu-mcp] 保持这个窗口开着；关掉就等于断开 MCP。按 Ctrl+C 结束。
"%PY%" server.py
if "%errorlevel%"=="2" (
  echo [zhihu-mcp] 已有实例在占端口，本窗口不再重启。
  pause
  exit /b 2
)
echo.
echo [zhihu-mcp] 服务退出（code %errorlevel%），3 秒后自动重启；按 Ctrl+C 彻底结束。
timeout /t 3 /nobreak >nul
goto loop
