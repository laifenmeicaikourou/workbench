@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 工作台启动中：http://127.0.0.1:8765
echo （这个窗口别关，关了服务就停了；要停就关窗口或跑 stop.bat）
start "" http://127.0.0.1:8765
python workbench.py serve
if errorlevel 1 (
  echo.
  echo 启动失败。如果报的是端口被占用，说明已经有一个在工作台在跑了，
  echo 直接在浏览器刷新 http://127.0.0.1:8765 即可。
  echo 否则请先确认 python 可用：python --version
  pause
)
