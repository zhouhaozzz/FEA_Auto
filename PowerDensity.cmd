@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=..\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo See README.md for installation instructions.
  pause
  exit /b 1
)
"%PY%" -m studio convert
if errorlevel 1 pause
