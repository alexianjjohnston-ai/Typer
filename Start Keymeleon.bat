@echo off
rem Double-click launcher for Keymeleon on Windows.
rem Finds Python 3.10+, installs the libraries the first time,
rem then starts keymeleon.py from this same folder.
setlocal
cd /d "%~dp0"

rem Prefer the "py" launcher; fall back to "python" on PATH.
rem (The Microsoft Store "python" stub fails the version check and is skipped.)
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PY=py -3"
if not defined PY (
    python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && set "PY=python"
)

if not defined PY (
    echo Keymeleon needs Python 3.10 or newer, and none was found.
    echo.
    echo Opening python.org: download the Windows installer, run it
    echo ^(tick "Add python.exe to PATH"^), then double-click "Start Keymeleon" again.
    start "" "https://www.python.org/downloads/windows/"
    goto fail
)

for /f "delims=" %%v in ('%PY% --version') do echo Using %%v

%PY% -c "import tkinter" >nul 2>&1
if errorlevel 1 (
    echo This Python has no Tkinter ^(window toolkit^).
    echo Re-run the python.org installer, choose Modify, and tick "tcl/tk and IDLE".
    goto fail
)

rem Keep Keymeleon's libraries in a private environment inside this folder.
set "VPY=%CD%\.venv\Scripts\python.exe"
if not exist "%VPY%" (
    echo First run: creating Keymeleon's private Python environment...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo Couldn't create the environment. Copy the messages above and send them over.
        goto fail
    )
)

"%VPY%" -c "import pyautogui, customtkinter" >nul 2>&1
if errorlevel 1 (
    echo Installing pyautogui and customtkinter ^(about a minute, first run only^)...
    "%VPY%" -m pip install --upgrade pip pyautogui customtkinter
    if errorlevel 1 (
        echo.
        echo Installing the libraries failed. Copy the messages above and send them over.
        goto fail
    )
)

echo Starting Keymeleon... ^(closing this window quits the app^)
"%VPY%" keymeleon.py
if errorlevel 1 (
    echo.
    echo Keymeleon exited with an error. Copy the messages above and send them over.
    goto fail
)
exit /b 0

:fail
echo.
pause
exit /b 1
