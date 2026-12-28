@echo off
rem Opens the signal screen on simulated prices, at any hour. No account is needed.
cd /d "%~dp0.."
start "Practice market" "%~dp0practice-market.bat"
set UPSTOX_SOURCE=mock
timeout /t 5 /nobreak >nul
uv run --no-dev --extra engine display
pause
