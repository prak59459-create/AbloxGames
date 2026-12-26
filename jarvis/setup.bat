@echo off
rem Installs everything JARVIS needs. It can be run again at any time.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
if not defined JARVIS_NO_PAUSE pause
