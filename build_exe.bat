@echo off
rem Build the standalone StreamDock N4 -> Bitwig bridge executable.
rem Output: dist\StreamDockBitwigBridge.exe (single file, no Python needed).
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
  echo [setup] Creating virtual environment...
  python -m venv .venv || goto :error
  "%PY%" -m pip install --upgrade pip
  "%PY%" -m pip install -r requirements.txt || goto :error
)
"%PY%" -m pip install --quiet pyinstaller || goto :error

if not exist "vendor\StreamDock-Device-SDK\Python-SDK\src\StreamDock" (
  echo [setup] Fetching StreamDock Device SDK...
  git clone --depth 1 https://github.com/MiraboxSpace/StreamDock-Device-SDK.git vendor\StreamDock-Device-SDK || goto :error
)

echo [build] Freezing standalone exe (this takes a minute or two)...
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name StreamDockBitwigBridge ^
  --icon "assets\app.ico" ^
  --add-data "assets\app.ico;assets" ^
  --add-data "assets\iconset.jpg;assets" ^
  --add-data "vendor\StreamDock-Device-SDK\Python-SDK\src;StreamDockSDK" ^
  --collect-all mido --hidden-import rtmidi ^
  --hidden-import wmi --hidden-import pythoncom --hidden-import pywintypes ^
  --collect-all pyaudiowpatch --hidden-import _portaudiowpatch ^
  --hidden-import numpy ^
  main.py || goto :error

echo.
echo Build complete: dist\StreamDockBitwigBridge.exe
echo Tip: run it with --check for a diagnostics log, --mock without hardware.
goto :eof

:error
echo.
echo Build failed - see the messages above.
pause
exit /b 1
