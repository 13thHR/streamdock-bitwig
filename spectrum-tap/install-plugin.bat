@echo off
rem Installs SpectrumTap.clap into Bitwig's default CLAP folder.
rem Double-click: requests elevation, copies, done.
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator privileges...
    powershell -Command "Start-Process cmd -ArgumentList '/c','\"%~f0\"' -Verb RunAs"
    exit /b
)
if not exist "C:\Program Files\Common Files\CLAP" mkdir "C:\Program Files\Common Files\CLAP"
copy /Y "%~dp0SpectrumTap.clap" "C:\Program Files\Common Files\CLAP\"
if %errorlevel% equ 0 (
    echo.
    echo Installed: C:\Program Files\Common Files\CLAP\SpectrumTap.clap
    echo In Bitwig: rescan plugins, then insert "Spectrum Tap" on the master track.
) else (
    echo Copy failed.
)
pause
