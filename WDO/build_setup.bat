@echo off
setlocal
cd /d "%~dp0"
title Building WDO
set PYTHONDONTWRITEBYTECODE=1

set "PY="
py -3 --version >nul 2>nul && set "PY=py -3"
if not defined PY (
    python --version >nul 2>nul && set "PY=python"
)
if not defined PY goto :nopython

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 goto :oldpython

if not exist "%~dp0src\app.py" goto :noapp

echo [1/3] Preparing a private Python environment in the _build folder...
%PY% -m venv "_build\venv" || goto :fail
call "_build\venv\Scripts\activate.bat" || goto :fail

echo [2/3] Installing the build tools - needs internet...
python -m pip install --upgrade pip >nul
python -m pip install --upgrade -r tools\requirements.txt pyinstaller || goto :fail

echo [3/3] Building WDO-Setup.exe and proving that it works. This takes several minutes...
python tools\build.py %* || goto :fail

echo.
echo Done. Your installer is in the release folder: WDO-Setup.exe
echo That one file is all you need to share. Setup creates everything else when it runs.
explorer "%~dp0release"
pause
exit /b 0

:nopython
echo Python was not found. Install Python 3.10 or newer from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" in the installer, then double-click this file again.
pause
exit /b 1

:oldpython
echo Your Python is older than 3.10. Install a newer one from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" in the installer, then double-click this file again.
pause
exit /b 1

:noapp
echo The src folder is not next to this file. Extract the whole zip first, then run build_setup.bat
echo from the extracted folder. It does not work from inside the zip window.
pause
exit /b 1

:fail
echo.
echo Something went wrong. The reason is printed above and saved in _build\build.log
echo Please send me the text above, or that file. It is being shown to you now.
if exist "%~dp0_build\build.log" explorer /select,"%~dp0_build\build.log"
pause
exit /b 1
