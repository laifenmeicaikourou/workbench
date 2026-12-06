@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================
echo   工作台提醒
echo ==========================================
echo.
python workbench.py autosync
echo.
python workbench.py remind
echo.
echo ==========================================
echo 看完关掉这个窗口就行，10 分钟后它自己会关。
ping -n 600 127.0.0.1 >nul
