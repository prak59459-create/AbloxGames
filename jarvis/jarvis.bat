@echo off
rem Starts JARVIS. Also: jarvis.bat --text / doctor / bench
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\jarvis.exe" (
    echo Please run setup.bat first.
    pause
    exit /b 1
)
".venv\Scripts\jarvis.exe" %*
if errorlevel 1 if not defined JARVIS_NO_PAUSE pause
