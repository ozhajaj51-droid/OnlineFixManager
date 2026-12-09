@echo off
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  for %%D in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
  ) do if exist %%D if not defined PY set "PY=%%~D"
)
if not defined PY ( echo Python 3.10+ required. & pause & exit /b 1 )

%PY% -m pip install --quiet --disable-pip-version-check requests pillow selenium pyinstaller

%PY% -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name OnlineFixManager ^
  --uac-admin ^
  --icon "assets\icon.ico" ^
  --add-data "assets;assets" ^
  --hidden-import PIL._tkinter_finder ^
  --collect-all selenium ^
  main.py

echo.
echo built: dist\OnlineFixManager.exe
pause
