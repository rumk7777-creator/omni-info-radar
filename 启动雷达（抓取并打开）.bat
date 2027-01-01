@echo off
cd /d "%~dp0"
echo ==========================================
echo   RepoCourier Radar - Fetch and Open
echo ==========================================
echo.
echo [1/2] Fetching and analyzing latest sources...
uv run repo-courier-radar
if errorlevel 1 (
    echo.
    echo [Warn] Fetch finished with warnings, opening web view...
)
echo.
echo [2/2] Starting local web server on port 8001...
echo (Close this window to stop the server. If port 8001 is already running, just refresh Chrome.)
echo.
uv run --extra web repo-courier-web --open
pause
