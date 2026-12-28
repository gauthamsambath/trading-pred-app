@echo off
rem Downloads the option history from Dhan. Run it again to resume.
cd /d "%~dp0.."
uv run --no-dev collector download-history
pause
