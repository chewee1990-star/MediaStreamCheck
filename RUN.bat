@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>&1
if errorlevel 1 (
  echo Python launcher ^(py^) not found. Install Python 3.11 first.
  exit /b 1
)

py -3.11 -c "import sys" >nul 2>&1
if errorlevel 1 (
  echo Python 3.11 is not registered with py. Install Python 3.11.
  exit /b 1
)

py -3.11 RUN.py %*
exit /b %ERRORLEVEL%
