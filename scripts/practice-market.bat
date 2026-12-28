@echo off
rem Starts a practice market with invented prices, open at any hour. Leave the window open.
cd /d "%~dp0.."
uv run --no-dev mock-upstox --open
pause
