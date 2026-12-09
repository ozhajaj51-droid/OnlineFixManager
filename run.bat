@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  for %%D in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
  ) do if exist %%D if not defined PY set "PY=%%~D"
)
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python 3.10+ is required. Install it from python.org and run this again.
  pause
  exit /b 1
)

%PY% -c "import requests, PIL, selenium" >nul 2>nul || (
  echo installing requests + pillow + selenium...
  %PY% -m pip install --quiet --disable-pip-version-check requests pillow selenium
)
start "" %PY% main.py
exit /b 0
