@echo off
chcp 936 >nul
cd /d "%~dp0"
echo 工作台启动中：http://127.0.0.1:8765
echo 这个窗口别关，关了服务就停；要停就关窗口或跑 stop.bat
start "" http://127.0.0.1:8765
python workbench.py serve
if errorlevel 1 (
  echo.
  echo 启动失败。若报端口被占用，说明已经有一个工作台在跑，刷新浏览器即可。
  echo 否则先确认 python 可用：python --version
  pause
)
