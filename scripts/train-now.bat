@echo off
rem Trains and tests on all stored prices, then opens the report.
rem The first run takes a while. Later runs only work on what is new.
cd /d "%~dp0.."
uv run --no-dev --extra engine engine evening --open
pause
