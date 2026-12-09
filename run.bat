@echo off
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [setup] Creating virtual environment...
    python -m venv .venv || goto :error
    "%PY%" -m pip install --upgrade pip
    "%PY%" -m pip install -r requirements.txt || goto :error
)

if not exist "vendor\StreamDock-Device-SDK\Python-SDK\src\StreamDock" (
    echo [setup] Fetching StreamDock Device SDK...
    git clone --depth 1 https://github.com/MiraboxSpace/StreamDock-Device-SDK.git vendor\StreamDock-Device-SDK || goto :error
)

"%PY%" main.py %*
goto :eof

:error
echo.
echo Setup failed - see the messages above.
pause
exit /b 1