@echo off
rem Opens the signal screen on live Upstox prices. Closing this black window stops the app.
cd /d "%~dp0.."
uv run --no-dev --extra engine display
pause
