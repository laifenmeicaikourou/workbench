@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting workbench at http://127.0.0.1:8765
start "" http://127.0.0.1:8765
python workbench.py serve
if errorlevel 1 (
  echo.
  echo Failed. Check python is installed: python --version
  pause
)
