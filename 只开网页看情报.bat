@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==========================================
echo   RepoCourier 个人情报雷达 - 仅打开网页
echo ==========================================
echo.
echo 正在启动本地服务并自动打开浏览器...
echo （关闭此窗口即可停止本地服务）
echo.
uv run --extra web repo-courier-web --open
pause
