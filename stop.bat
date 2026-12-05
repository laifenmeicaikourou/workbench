@echo off
chcp 65001 >nul
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do (
  echo Stopping PID %%a
  taskkill /F /PID %%a >nul 2>&1
)
echo Workbench stopped.
