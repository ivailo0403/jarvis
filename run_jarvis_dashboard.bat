@echo off
rem Opens the JARVIS dashboard. If JARVIS is not running yet, this starts him in the background.
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo JARVIS is not installed yet. Run scripts\install.ps1 first.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m jarvis.dashboard %*
