@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==========================================
echo   RepoCourier 个人情报雷达 - 抓取并打开
echo ==========================================
echo.
echo [1/2] 正在抓取并分析最新情报...
uv run repo-courier-radar
if errorlevel 1 (
    echo.
    echo [提示] 抓取过程出现异常，仍将为你打开本地网页查看已有情报...
)

echo.
echo [2/2] 正在启动本地服务并自动打开浏览器...
echo （关闭此窗口即可停止本地服务）
echo.
uv run --extra web repo-courier-web --open
pause
