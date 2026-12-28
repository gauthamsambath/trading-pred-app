@echo off
rem Looks for gaps in today's recording.
cd /d "%~dp0.."
uv run --no-dev collector check
pause
