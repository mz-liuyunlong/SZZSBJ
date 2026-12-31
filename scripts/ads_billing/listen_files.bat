@echo off
setlocal
if not defined ADS_PILOT_DEVICE_TOKEN (
  echo Missing ADS_PILOT_DEVICE_TOKEN. Start from the authorized pilot session.
  exit /b 2
)
set "DIR=%LOCALAPPDATA%\SZZSBJ\ads-billing"
if not exist "%DIR%" mkdir "%DIR%"
if not exist "%DIR%" exit /b 3
set "MODE=--listen"
if /I "%~1"=="once" set "MODE="
if not defined ADS_EXPORT_ROOT set "ADS_EXPORT_ROOT=D:\ziniao_downloads\by_store"
for /f "delims=" %%P in ('uv python find --offline 3.13') do set "PYTHON_BIN=%%P"
if not defined PYTHON_BIN exit /b 4
"%PYTHON_BIN%" -B -u "%~dp0agent.py" "%~dp0." "%DIR%\{store}-files.pending" --from-files "%ADS_EXPORT_ROOT%" %MODE%
exit /b %errorlevel%
