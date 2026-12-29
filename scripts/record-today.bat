@echo off
rem Records live Nifty 50 and Bank Nifty prices until the market closes. Leave the window open.
cd /d "%~dp0.."
uv run --no-dev collector record
pause
