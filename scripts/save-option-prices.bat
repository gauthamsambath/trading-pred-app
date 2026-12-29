@echo off
rem Saves the real one-minute option prices of the day. record-today.bat already does this.
cd /d "%~dp0.."
uv run --no-dev collector save-options
pause
