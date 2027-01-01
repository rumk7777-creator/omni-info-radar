@echo off
cd /d "%~dp0"
echo ==========================================
echo   RepoCourier Radar - Open Web Only
echo ==========================================
echo.
echo Starting local web server on port 8001...
echo (Close this window to stop the server.)
echo.
uv run --extra web repo-courier-web --open
pause
