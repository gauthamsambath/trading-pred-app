@echo off
rem Small test that shows what Dhan offers, before the full download.
cd /d "%~dp0.."
uv run --no-dev collector test-dhan
pause
