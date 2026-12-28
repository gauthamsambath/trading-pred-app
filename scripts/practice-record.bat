@echo off
rem Records the practice market. Start practice-market.bat first.
cd /d "%~dp0.."
set UPSTOX_SOURCE=mock
uv run --no-dev collector record
pause
